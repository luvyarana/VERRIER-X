"""One request from start to finish: search, fetch, clean, align, render, describe."""

import hashlib
import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from astropy.time import Time
from scipy import ndimage

from . import align, archive, config, motion, prepare, render

_pool = ThreadPoolExecutor(config.WORKERS)
# Cleaning and resampling, which need the memory, run COMPUTE_WORKERS at a time, and at
# most IN_FLIGHT raw cutouts exist at once (downloading or waiting to be cleaned).
_compute = threading.BoundedSemaphore(config.COMPUTE_WORKERS)
_in_flight = threading.BoundedSemaphore(max(config.IN_FLIGHT, config.COMPUTE_WORKERS))


def request_key(ra: float, dec: float, fov: float, band: int, mode: str, track: dict | None = None) -> str:
    text = f"{ra:.5f}_{dec:.5f}_{fov:.2f}_{band}_{mode}_{config.PIPELINE_VERSION}"
    if mode == "tracked" and track:
        text += f"_{track['pm_ra']:.1f}_{track['pm_dec']:.1f}_{track['parallax']:.2f}_{track['epoch']:.2f}"
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def exposure_fingerprint(exposures: list[dict], band: int) -> str:
    """Short hash of the exposures available in one detector. It changes when a data
    release adds (or reprocesses away) exposures of the position."""
    ids = sorted(e["id"] for e in exposures if e["detector"] == band)
    return hashlib.sha1(",".join(ids).encode()).hexdigest()[:12]


def result_path(key: str):
    return config.CACHE_DIR / "frames" / key / "result.json"


def assign_seasons(mjds: list[float]) -> list[int]:
    """Season number for each time (sorted ascending); a gap over 30 days starts a new one."""
    seasons, current = [], 0
    for i, mjd in enumerate(mjds):
        if i and mjd - mjds[i - 1] > config.SEASON_GAP_DAYS:
            current += 1
        seasons.append(current)
    return seasons


def pick_evenly(items: list, limit: int) -> list:
    """At most `limit` items, spread evenly through the list."""
    if len(items) <= limit:
        return items
    return [items[i] for i in np.unique(np.linspace(0, len(items) - 1, limit).round().astype(int))]


def image_noise(image: np.ndarray) -> float:
    """Noise of an image from the median absolute deviation of its pixels."""
    values = image[np.isfinite(image)]
    return 1.4826 * float(np.median(np.abs(values - np.median(values)))) if values.size else 0.0


def _round(value, digits=4):
    return None if value is None else round(float(value), digits)


def single_frame(frame: dict, season: int) -> dict:
    """Description of one exposure, plus its image."""
    e = frame["exposure"]
    return {
        "id": e["id"],
        "time": frame["date"] or Time(frame["mjd"], format="mjd").isot,
        "mjd": frame["mjd"],
        "season": season,
        "detector": e["detector"],
        "wavelength_um": frame["wavelength_um"],
        "bandwidth_um": frame["bandwidth_um"],
        "n_exposures": 1,
        "coverage": round(frame["coverage"], 3),
        "bad_fraction": round(frame["bad_fraction"], 4),
        "saturated_pixels": frame["saturated_pixels"],
        "target_flags": frame["target_flags"],
        "flag_fractions": frame["flag_fractions"],
        "collection": e["collection"],
        "source_url": e["irsa_url"],
        "image": frame["image"],
    }


def stack_season(season: int, group: list[dict]) -> dict:
    """All exposures of one season combined (median of each pixel).

    The median ignores a value that appears in only a few exposures, so cosmic-ray
    hits and other one-off artefacts drop out, and the noise falls roughly with the
    square root of the number of exposures. The exposures are at different
    wavelengths within the detector's range, so the result is a broad-band image.
    """
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        image = np.nanmedian(np.array([f["image"] for f in group]), axis=0).astype("f4")
    waves = [f["wavelength_um"] for f in group if f["wavelength_um"] is not None]
    mjd = float(np.median([f["mjd"] for f in group]))
    first = group[0]["exposure"]
    return {
        "id": f"season-{season}",
        "time": Time(mjd, format="mjd").isot,
        "time_start": group[0]["date"],
        "time_end": group[-1]["date"],
        "mjd": mjd,
        "season": season,
        "detector": first["detector"],
        "wavelength_um": _round(np.median(waves)) if waves else None,
        "wavelength_min_um": _round(min(waves)) if waves else None,
        "wavelength_max_um": _round(max(waves)) if waves else None,
        "bandwidth_um": None,
        "n_exposures": len(group),
        "coverage": round(float(np.mean(np.isfinite(image))), 3),
        "bad_fraction": round(float(np.mean([f["bad_fraction"] for f in group])), 4),
        "saturated_pixels": int(np.median([f["saturated_pixels"] for f in group])),
        "target_flags": sorted({name for f in group for name in f["target_flags"]}),
        "flag_fractions": {
            name: round(float(np.mean([f["flag_fractions"].get(name, 0.0) for f in group])), 4)
            for name in sorted({n for f in group for n in f["flag_fractions"]})
        },
        "collection": first["collection"],
        "source_url": first["irsa_url"],
        "image": image,
    }


def difference(later: dict, first: dict) -> dict:
    """A later visit minus the first visit (both already combined).

    Anything that did not change cancels. An object that moved leaves a negative
    spot where it was and a positive spot where it is now. Bright stars leave some
    residue, because the two visits sample different wavelengths.
    """
    return {
        **later,
        "id": f"{later['id']}-minus-{first['id']}",
        "image": later["image"] - first["image"],
        "n_exposures": later["n_exposures"] + first["n_exposures"],
        "minus": {k: first[k] for k in ("season", "time_start", "time_end", "n_exposures")},
        "coverage": round(float(np.mean(np.isfinite(later["image"] - first["image"]))), 3),
    }


def _nanmedian(images: list[np.ndarray]) -> np.ndarray:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmedian(np.array(images), axis=0).astype("f4")


def track_position(ra: float, dec: float, track: dict, mjd: float) -> tuple[float, float]:
    return motion.position_at(ra, dec, track["pm_ra"], track["pm_dec"], track["parallax"], mjd, track["epoch"])


def track_span_arcsec(ra: float, dec: float, track: dict, mjds: list[float]) -> float:
    """Largest distance the object moves between any two of these times (arcseconds)."""
    points = [track_position(ra, dec, track, m) for m in mjds]
    return max((motion.separation_arcsec(a, b) for a in points for b in points), default=0.0)


def shift_and_stack(frames: list[dict], seasons: list[int], ra: float, dec: float, track: dict, grid, size: int,
                    pad: int):
    """Line every exposure up on a moving object and combine them: one frame per visit,
    then one for all visits together.

    Before shifting, the fixed sky can be removed from each exposure: the median of the
    exposures from the other visits (aligned on the sky) is subtracted, so stars that do
    not move cancel. That only works if the object has moved on by then; otherwise it
    is partly subtracted from itself. So the sky is removed only when, for every visit,
    some other visit has the object at least MIN_TRACK_GAP_PX native pixels away, and
    only those visits are used. Otherwise the exposures are shifted without it, and
    fixed stars stay in the picture (the median across visits blurs them).

    Each exposure is then shifted so that the object's predicted position at that
    exposure's time lands on the centre, and the shifted exposures are combined
    (median). Returns the stacked items, whether the sky was removed, and any warnings.
    """
    warnings = []
    visits = sorted(set(seasons))
    by_visit = {v: [f for f, s in zip(frames, seasons) if s == v] for v in visits}
    where = {v: track_position(ra, dec, track, float(np.median([f["mjd"] for f in g]))) for v, g in by_visit.items()}
    gap = config.MIN_TRACK_GAP_PX * config.PIXEL_ARCSEC
    usable = {v: [w for w in visits if w != v and motion.separation_arcsec(where[v], where[w]) >= gap] for v in visits}
    reference = {}
    if len(visits) == 1:
        warnings.append("Only one visit covers this position, so fixed stars are not removed.")
    elif all(usable.values()):
        for v in visits:
            reference[v] = _nanmedian([f["image"] for w in usable[v] for f in by_visit[w]])
    else:
        closest = max(min(motion.separation_arcsec(where[v], where[w]) for w in visits if w != v) for v in visits
                      if not usable[v])
        warnings.append(
            f"The object moves only about {closest:.0f} arcseconds between visits, less than "
            f"{config.MIN_TRACK_GAP_PX} SPHEREx pixels, so fixed stars are not removed (that would remove part of "
            "the object too). Look for something that stays on the centre while the stars around it shift."
        )
    centre = (size - 1) / 2
    shifted = []
    for f, v in zip(frames, seasons):
        diff = f["image"] - reference[v] if v in reference else f["image"]
        x, y = grid.world_to_pixel_values(*track_position(ra, dec, track, f["mjd"]))
        moved = ndimage.shift(np.nan_to_num(diff), (centre - float(y), centre - float(x)), order=1, cval=0.0)
        valid = ndimage.shift(np.isfinite(diff).astype("f4"), (centre - float(y), centre - float(x)), order=1, cval=0.0)
        moved[valid < 0.5] = np.nan
        shifted.append(moved[pad:size - pad, pad:size - pad].astype("f4"))
    for f, image in zip(frames, shifted):
        f["image"] = image
    items = [stack_season(v, [f for f in frames if f["season"] == v]) for v in visits]
    for item in items:
        item["id"] = f"tracked-{item['id']}"
    if len(visits) > 1:
        everything = stack_season(visits[-1] + 1, frames)
        everything.update(id="tracked-all", all_visits=True)
        items.append(everything)
    return items, bool(reference), warnings


def _one_frame(exposure, ra, dec, half, grid, size):
    with _in_flight:
        cut = archive.fetch_cutout(exposure, ra, dec, half)
        with _compute:
            clean, stats = prepare.prepare(cut["image"], cut["flags"])
            aligned = align.align(clean, archive.cutout_wcs(cut), grid, size)
            del clean
        x0, _, y0, _ = cut["box"]
        tx, ty = int(round(cut["target_xy"][0])) - x0, int(round(cut["target_xy"][1])) - y0
        inside = 0 <= ty < cut["flags"].shape[0] and 0 <= tx < cut["flags"].shape[1]
        return {
            "exposure": exposure,
            "image": aligned,
            "coverage": float(np.mean(np.isfinite(aligned))),
            "target_flags": prepare.flag_names(int(cut["flags"][ty, tx])) if inside else [],
            "flag_fractions": prepare.flag_fractions(cut["flags"]),
            "cached": cut["cached"],
            **{k: cut[k] for k in ("mjd", "date", "wavelength_um", "bandwidth_um")},
            **stats,
        }


def build_frames(ra: float, dec: float, fov: float, band: int, mode: str = "exposures", progress=None,
                 track: dict | None = None) -> dict:
    """Run the pipeline, write PNGs and result.json to the cache, and return the result.

    mode "tracked" needs `track` = {pm_ra, pm_dec (mas/yr), parallax (mas), epoch (year)}:
    (ra, dec) is then the object's position at that epoch.
    """
    progress = progress or (lambda **kw: None)
    if mode == "tracked" and not track:
        raise ValueError("The tracked view needs a motion.")
    track = track if mode == "tracked" else None
    key = request_key(ra, dec, fov, band, mode, track)
    out_dir = result_path(key).parent
    warnings = []

    progress(stage="search", message="Searching the SPHEREx archive")
    found = archive.search(ra, dec)
    if found["errors"]:
        warnings.append("Part of the archive search failed, so some exposures may be missing.")
    per_detector = {str(d): sum(e["detector"] == d for e in found["exposures"]) for d in range(1, 7)}
    in_band = [e for e in found["exposures"] if e["detector"] == band]
    chosen = pick_evenly(in_band, config.MAX_EXPOSURES)
    if len(chosen) < len(in_band):
        warnings.append(f"Showing {len(chosen)} of {len(in_band)} exposures, spread evenly in time.")

    pad, span = 0, 0.0
    if track:
        # Widen the grid by however far the object travels, so it stays inside after shifting.
        epoch_mjd = motion.J2000_MJD + (track["epoch"] - 2000.0) * motion.DAYS_PER_YEAR
        span = track_span_arcsec(ra, dec, track, [e["mjd"] for e in chosen] + [epoch_mjd])
        if span > config.MAX_TRACK_ARCSEC:
            raise archive.ArchiveError(
                f"That motion carries the object {span / 60:.0f} arcminutes across these dates, more than this view can follow."
            )
    grid, size, scale = align.target_grid(ra, dec, fov)
    if track:
        pad = int(np.ceil(span / scale)) + 2
        grid, size, scale = align.target_grid(ra, dec, fov, pad)
    half = align.cutout_half_size(fov) + int(np.ceil(span / config.PIXEL_ARCSEC))
    frames, failed, downloaded = [], 0, 0
    futures = [_pool.submit(_one_frame, e, ra, dec, half, grid, size) for e in chosen]
    for n, future in enumerate(as_completed(futures), 1):
        try:
            frame = future.result()
            downloaded += not frame["cached"]
            if frame["coverage"] >= config.MIN_COVERAGE:
                frames.append(frame)
        except Exception:  # one bad exposure must not sink the whole request
            failed += 1
        progress(stage="fetch", done=n, total=len(chosen), message=f"Fetched {n} of {len(chosen)} exposures")
    if failed:
        warnings.append(f"{failed} exposures could not be read and were skipped.")
    if chosen and failed == len(chosen):
        raise archive.ArchiveError("None of the exposures could be downloaded. Please try again.")

    fingerprint = exposure_fingerprint(found["exposures"], band)
    progress(stage="render", message="Rendering frames")
    frames.sort(key=lambda f: f["mjd"])
    seasons = assign_seasons([f["mjd"] for f in frames])
    signed = mode == "difference"
    if mode == "tracked":
        for f, s in zip(frames, seasons):
            f["season"] = s
        items, sky_removed, notes = (shift_and_stack(frames, seasons, ra, dec, track, grid, size, pad)
                                     if frames else ([], False, []))
        warnings.extend(notes)
        signed = sky_removed  # with the fixed sky removed, values scatter around zero
        noise = float(np.median([image_noise(i["image"]) for i in items])) if items else 0.0
    elif mode in ("seasons", "difference"):
        items = [stack_season(s, [f for f, k in zip(frames, seasons) if k == s]) for s in sorted(set(seasons))]
        if signed:
            if len(items) == 1:
                warnings.append("Only one visit covers this position, so there is nothing to subtract yet.")
            items = [difference(later, items[0]) for later in items[1:]]
        noise = float(np.median([image_noise(i["image"]) for i in items])) if items else 0.0
    else:
        items = [single_frame(f, s) for f, s in zip(frames, seasons)]
        noise = float(np.median([f["noise"] for f in frames])) if frames else 0.0
    if signed:
        noise = noise or 1.0
        low, high, soft = -12 * noise, 12 * noise, 2 * noise
    else:
        low, high, soft = render.stretch_limits([i["image"] for i in items], noise, config.STRETCH_SAMPLE)
    out_dir.mkdir(parents=True, exist_ok=True)
    listing = []
    for i, item in enumerate(items):
        image = item.pop("image")
        png = render.to_png_signed(image, high, soft) if signed else render.to_png(image, low, high, soft)
        (out_dir / f"{i:03d}.png").write_bytes(png)
        # The fingerprint in the address makes browsers fetch new images after a rebuild,
        # although the frame files are served as never changing.
        listing.append({"index": i, **item, "png_url": f"/api/frame/{key}/{i:03d}.png?v={fingerprint}"})
    season_list = [
        {"index": s, "start": group[0]["date"][:10], "end": group[-1]["date"][:10], "frames": len(group)}
        for s in sorted(set(seasons))
        for group in [[f for f, k in zip(frames, seasons) if k == s]]
    ]
    result = {
        "status": "done",
        "key": key,
        "request": {"ra": ra, "dec": dec, "fov_arcmin": fov, "band": band, "mode": mode},
        "grid": {"size_px": size - 2 * pad, "scale_arcsec": round(scale, 4), "orientation": "north up, east left"},
        "track": None if not track else {
            **track, "moved_arcsec": round(track_span_arcsec(ra, dec, track, [f["mjd"] for f in frames]), 2),
            "sky_removed": signed,
        },
        "stretch": {"low": low, "high": high, "unit": "MJy/sr", "scale": "asinh", "signed": signed},
        "exposures_per_detector": per_detector,
        "exposures_in_band": len(in_band),
        "exposure_fingerprint": fingerprint,
        "checked_at": round(time.time()),
        "downloaded": downloaded,
        "seasons": season_list,
        "frames": listing,
        "warnings": warnings,
        "complete": not found["errors"],
    }
    if result["complete"]:  # an incomplete answer is returned but not kept, so the next call retries
        result_path(key).write_text(json.dumps(result))
    return result
