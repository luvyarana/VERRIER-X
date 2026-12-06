"""V20: forced PSF photometry of WISE 0855 on native SPHEREx pixels, with a null test.

Replaces the "peak pixel within 16 arcseconds over per-pixel noise" numbers from V19,
which overstated the significance (see docs/targets.md section 6.3).

For every exposure of the position in the chosen detectors:
- fit, on the original 6.15-arcsecond pixels and with the file's own PSF and VARIANCE,
  a constant sky, every Gaia star near the target (G < 17, moved to the date), and
  WISE 0855 at the position predicted from its proper motion and parallax;
- fit the same model with WISE 0855 held still at its mean position ("static"), and
  with no WISE 0855 at all ("none");
- fit a PSF at 16 empty sky positions 30-52 arcseconds away (the null test). Their
  per-visit signal-to-noise should scatter around 0 with spread 1 if the error bars are
  right; the measured spread is used to correct the target's significance.

Each SPHEREx exposure sees the target at a different wavelength (the detector has a
linear variable filter), and WISE 0855's brightness changes steeply between 3.8 and
5 microns. So the exposures are also combined in four wavelength bins per detector: a
coarse spectrum, whose reduced chi-squared tests whether the error bars are honest
once the spectral slope is taken out.

Run from the backend folder (needs the network, about 4 minutes):
    PYTHONPATH=. uv run python ../scripts/v20_wise0855_photometry.py ../docs/wise0855_photometry.json
"""

import json
import math
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from app import archive, config, pipeline
from app import photometry as ph

warnings.simplefilter("ignore")
SEED = Path(__file__).resolve().parents[1] / "backend" / "seed"

# WISE 0855: Luhman (2014) position at epoch 2010.42, proper motion and parallax as in
# docs/targets.md (Kirkpatrick et al. 2021 / Luhman & Esplin 2016).
TARGET = ph.Astrometry(ra=133.795131, dec=-7.245146, epoch=2010.42, pmra=-8123.7, pmdec=673.2, parallax=439.0)
SEARCH_POS = (133.7597, -7.2422)  # where the stored exposure lists were searched
DETECTORS = [5, 6, 3]  # 5 and 6: where WISE 0855 is bright; 3: control, where it should be absent
N_NULL, NULL_RADIUS_PX = 16, (5.0, 8.5)
BOX = 5  # fit box half-size in native pixels (11 x 11 pixels, about 68 arcseconds)


def exposures(detector: int) -> list[dict]:
    rows, seen = [], set()
    for collection in config.COLLECTIONS:
        path = SEED / "search" / f"{collection}_{SEARCH_POS[0]:.4f}_{SEARCH_POS[1]:.4f}.json"
        if not path.exists():
            continue
        for row in json.loads(path.read_text()):
            row["id"] = archive.exposure_id(row["irsa_url"])
            if row["detector"] == detector and row["id"] not in seen:
                seen.add(row["id"])
                rows.append({**row, "url": row["irsa_url"].replace(config.IRSA_PREFIX, config.S3_PREFIX)})
    return sorted(rows, key=lambda r: r["mjd"])


def gaia_stars() -> list[ph.Astrometry]:
    data = json.loads((SEED / "gaia" / "133.7597_-7.2422_10.0.json").read_text())
    return [ph.Astrometry(s["ra"], s["dec"], 2016.0, s["pmra"], s["pmdec"], s["parallax"] or 0.0) for s in data["stars"]]


def null_positions(mid_mjd: float, stars: list[ph.Astrometry]) -> list[tuple[float, float]]:
    """Sky positions on a ring around the target, at least 15 arcseconds (2.4 pixels) from any
    Gaia star and from each other."""
    ra0, dec0 = TARGET.at(mid_mjd)
    rng = np.random.default_rng(855)
    out = []
    for _ in range(100_000):
        if len(out) == N_NULL:
            break
        r = rng.uniform(*NULL_RADIUS_PX) * 6.15 / 3600
        a = rng.uniform(0, 2 * math.pi)
        ra, dec = ra0 + r * math.sin(a) / math.cos(math.radians(dec0)), dec0 + r * math.cos(a)
        far = all(math.hypot((s.ra - ra) * math.cos(math.radians(dec)), s.dec - dec) * 3600 > 15 for s in stars)
        apart = all(math.hypot((o[0] - ra) * math.cos(math.radians(dec)), o[1] - dec) * 3600 > 15 for o in out)
        if far and apart:
            out.append((ra, dec))
    if len(out) < N_NULL:
        raise RuntimeError(f"only {len(out)} empty positions found for the null test")
    return out


def measure_one(exposure, stars, mean_mjd, nulls):
    data = ph.load(exposure, *TARGET.at(exposure["mjd"]), half=14)
    mjd = data.mjd
    target_now = data.to_pixel(*TARGET.at(mjd))
    target_still = data.to_pixel(*TARGET.at(mean_mjd))
    star_px = [data.to_pixel(*s.at(mjd)) for s in stars]

    def near(p, q, r):
        return math.hypot(p[0] - q[0], p[1] - q[1]) <= r

    def fit(centre, extra):
        others = [p for p in star_px if near(p, centre, BOX + 2)]
        result = ph.forced_fit(data, extra + others, centre, BOX)
        return result

    out = {"id": data.id, "mjd": mjd, "date": data.date, "detector": data.detector, "wavelength_um": data.wavelength_um}
    moving = fit(target_now, [target_now])
    static = fit(target_now, [target_still])
    none = fit(target_now, [])
    out.update(flux=float(moving.flux[0]), error=float(moving.error[0]),
               chi2_moving=moving.chi2, chi2_static=static.chi2, chi2_none=none.chi2, dof=moving.dof,
               flux_static=float(static.flux[0]), error_static=float(static.error[0]))
    out["null"] = []
    for ra, dec in nulls:
        p = data.to_pixel(ra, dec)
        try:
            f = fit(p, [p])
            out["null"].append([float(f.flux[0]), float(f.error[0])])
        except ValueError:
            out["null"].append([None, None])
    return out


def visits(rows):
    seasons = pipeline.assign_seasons([r["mjd"] for r in rows])
    groups = {}
    for r, s in zip(rows, seasons):
        groups.setdefault(s, []).append(r)
    return groups


def main():
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    stars = gaia_stars()
    report = {"target": TARGET.__dict__, "box_half_px": BOX, "detectors": {}}
    for det in DETECTORS:
        exps = exposures(det)
        mean_mjd = float(np.mean([e["mjd"] for e in exps]))
        nulls = null_positions(mean_mjd, stars)
        with ThreadPoolExecutor(8) as pool:
            results = [r for r in pool.map(lambda e: _safe(measure_one, e, stars, mean_mjd, nulls), exps) if r]
        results.sort(key=lambda r: r["mjd"])
        groups = visits(results)
        null_snr, visit_rows = [], []
        for s, group in groups.items():
            target = ph.combine([g["flux"] for g in group], [g["error"] for g in group])
            for k in range(N_NULL):
                vals = [(g["null"][k][0], g["null"][k][1]) for g in group if g["null"][k][0] is not None]
                if vals:
                    c = ph.combine([v for v, _ in vals], [e for _, e in vals])
                    null_snr.append(c["snr"])
            visit_rows.append({
                "visit": s, "start": group[0]["date"][:10], "end": group[-1]["date"][:10], "n": len(group),
                "wavelength_um": [round(min(g["wavelength_um"] for g in group), 3), round(max(g["wavelength_um"] for g in group), 3)],
                **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in target.items()},
            })
        null_snr = np.array(null_snr)
        spread = float(1.4826 * np.median(np.abs(null_snr - np.median(null_snr))))
        all_target = ph.combine([r["flux"] for r in results], [r["error"] for r in results])
        chi_red = float(np.median([r["chi2_moving"] / r["dof"] for r in results]))
        d_static = float(sum(r["chi2_static"] - r["chi2_moving"] for r in results) / chi_red)
        d_none = float(sum(r["chi2_none"] - r["chi2_moving"] for r in results) / chi_red)
        for v in visit_rows:
            v["snr_corrected"] = round(v["snr"] / spread, 1) if v["snr"] is not None else None
        bins = spectrum(results)
        for b in bins:
            b["snr_corrected"] = round(b["snr"] / spread, 1)
        report["detectors"][str(det)] = {
            "exposures": len(results),
            "null_snr_median": round(float(np.median(null_snr)), 2),
            "null_snr_spread": round(spread, 2),
            "null_snr_max": round(float(np.max(null_snr)), 2),
            "median_reduced_chi2": round(chi_red, 2),
            "all_visits": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in all_target.items()},
            "all_visits_snr_corrected": round(all_target["snr"] / spread, 1),
            "delta_chi2_static_minus_moving": round(d_static, 1),
            "delta_chi2_none_minus_moving": round(d_none, 1),
            "visits": visit_rows,
            "spectrum": bins,
            "per_exposure": results,
        }
        print(f"\nDetector {det}: {len(results)} exposures; null S/N spread {spread:.2f} "
              f"(median {np.median(null_snr):+.2f}, max {np.max(null_snr):.1f}, n={len(null_snr)}); "
              f"median reduced chi2 {chi_red:.2f}")
        for v in visit_rows:
            print(f"  {v['start']}..{v['end']} n={v['n']:2d} {v['wavelength_um'][0]:.2f}-{v['wavelength_um'][1]:.2f} um: "
                  f"{v['flux']:.3f} +/- {v['error']:.3f} mJy, S/N {v['snr']:.1f} (corrected {v['snr_corrected']})")
        print(f"  all visits: {all_target['flux']:.3f} +/- {all_target['error']:.3f} mJy, "
              f"S/N {all_target['snr']:.1f} (corrected {all_target['snr'] / spread:.1f})")
        for b in bins:
            print(f"  {b['wavelength_um'][0]:.2f}-{b['wavelength_um'][1]:.2f} um n={b['n']:2d}: "
                  f"{b['flux']:.3f} +/- {b['error']:.3f} mJy, reduced chi2 {b['chi2_red']:.1f}, "
                  f"S/N corrected {b['snr_corrected']}")
        print(f"  delta chi2: static - moving = {d_static:+.1f}; none - moving = {d_none:+.1f}")
    if out_path:
        out_path.write_text(json.dumps(report, indent=1))
        print("\nwrote", out_path)


def spectrum(results: list[dict], bins: int = 4) -> list[dict]:
    """Combine per-exposure fluxes in equal-width wavelength bins."""
    wave = np.array([r["wavelength_um"] for r in results])
    edges = np.linspace(wave.min(), wave.max(), bins + 1)
    edges[-1] += 1e-9
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        inside = [r for r, w in zip(results, wave) if lo <= w < hi]
        if not inside:
            continue
        c = ph.combine([r["flux"] for r in inside], [r["error"] for r in inside])
        rows.append({
            "wavelength_um": [round(float(lo), 3), round(float(hi), 3)],
            **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()},
        })
    return rows


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:  # one unreadable exposure must not stop the run
        print("skipped", args[0].get("id"), type(exc).__name__, exc, file=sys.stderr)
        return None


if __name__ == "__main__":
    main()
