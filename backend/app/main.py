"""VERRIER-X backend: SPHEREx image sequences for any sky position.

Run from the backend folder:
    uv run uvicorn app.main:app --reload
"""

import json
import re
import threading
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import archive, config, overlays, pipeline, resolve as resolver
from .archive import ArchiveError

app = FastAPI(title="VERRIER-X", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])

_jobs: dict[str, dict] = {}
_lock = threading.Lock()
_checked: set[str] = set()  # cached results already checked for new exposures since the server started
# Requests are built MAX_JOBS at a time. Building one holds its frames in memory, so two
# at once on a small server (Render's free plan has 512 MB) is how it ran out of memory.
_slots = threading.BoundedSemaphore(config.MAX_JOBS)

BUSY = ("The server is busy with other positions right now. Please try again in a minute; "
        "the five example targets still load at once.")


def _run(key: str, args: tuple, track: dict | None = None) -> None:
    def progress(**update):
        _jobs[key].update(update)

    with _slots:
        progress(stage="starting", message="Starting")
        _build(key, args, progress, track)


def _build(key: str, args: tuple, progress, track: dict | None = None) -> None:
    try:
        result = pipeline.build_frames(*args, progress=progress, track=track)
        with _lock:
            if result["complete"]:
                _jobs.pop(key, None)  # now served from the disk cache
            else:
                _jobs[key] = result  # handed out once, then rebuilt on the next call
    except ArchiveError as exc:
        _jobs[key].update(status="error", message=str(exc))
    except Exception as exc:
        _jobs[key].update(status="error", message=f"Something went wrong while building the frames ({type(exc).__name__}).")


def _needs_check(key: str, result: dict, path) -> bool:
    """A cached result is checked against a fresh archive search once it is older than
    the search cache (SEARCH_TTL_DAYS), at most once per server run. A result from before
    this check was added counts from its file's date."""
    if key in _checked:
        return False
    checked = result.get("checked_at") or path.stat().st_mtime
    return time.time() - checked > config.SEARCH_TTL_DAYS * 86400


def _unchanged(found: dict, band: int, old: dict) -> bool:
    if "exposure_fingerprint" in old:
        return pipeline.exposure_fingerprint(found["exposures"], band) == old["exposure_fingerprint"]
    # Older results only stored how many exposures the detector had.
    return sum(e["detector"] == band for e in found["exposures"]) == old.get("exposures_in_band")


def _refresh(key: str, args: tuple, old: dict, track: dict | None = None) -> None:
    """Search the archive again; rebuild the frames if the exposures have changed,
    otherwise record that the cached result is still current. Runs in the background
    while the cached result keeps being served."""
    ra, dec, fov, band, mode = args
    try:
        found = archive.search(ra, dec)
        if found["errors"]:
            return  # an incomplete search proves nothing; try again after the next restart
        if not _unchanged(found, band, old):
            with _slots:  # a rebuild holds frames in memory like any other build
                pipeline.build_frames(*args, track=track)
            return
        fresh = {**old, "checked_at": round(time.time()),
                 "exposure_fingerprint": pipeline.exposure_fingerprint(found["exposures"], band)}
        path = pipeline.result_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        archive._write_atomic(path, json.dumps(fresh).encode())
    except Exception:
        pass  # the cached result stays in use; nothing to report to anyone
    finally:
        with _lock:
            _jobs.pop(f"refresh-{key}", None)


def _maybe_refresh(key: str, args: tuple, result: dict, path, track: dict | None = None) -> None:
    with _lock:
        if not _needs_check(key, result, path) or len(_jobs) >= config.MAX_BACKGROUND_JOBS:
            return
        _checked.add(key)
        _jobs[f"refresh-{key}"] = {"status": "working", "stage": "refresh"}
    threading.Thread(target=_refresh, args=(key, args, result, track), daemon=True).start()


@app.get("/api/health")
def health():
    return {"status": "ok", "collections": config.COLLECTIONS, "jobs_running": len(_jobs)}


@app.get("/api/frames")
def frames(
    ra: float = Query(..., ge=0, le=360, description="Right ascension, degrees (ICRS)"),
    dec: float = Query(..., ge=-90, le=90, description="Declination, degrees (ICRS)"),
    fov: float = Query(config.FOV_DEFAULT_ARCMIN, ge=config.FOV_MIN_ARCMIN, le=config.FOV_MAX_ARCMIN,
                       description="Field of view, arcminutes"),
    band: int = Query(2, ge=1, le=6, description="Detector 1-6 (0.75-5.0 microns)"),
    mode: str = Query("exposures", pattern="^(exposures|seasons|difference|tracked)$",
                      description="exposures: one frame per exposure; seasons: one combined frame per visit; "
                                  "difference: each later visit minus the first; tracked: each visit combined "
                                  "on an object moving with the given motion, then all visits together"),
    pm_ra: float = Query(0.0, ge=-config.MAX_PM_MAS, le=config.MAX_PM_MAS,
                         description="tracked only: motion in right ascension times cos(dec), mas/yr"),
    pm_dec: float = Query(0.0, ge=-config.MAX_PM_MAS, le=config.MAX_PM_MAS,
                          description="tracked only: motion in declination, mas/yr"),
    parallax: float = Query(0.0, ge=0, le=1000, description="tracked only: parallax, mas"),
):
    """Frame list for a position. The first call starts the work and returns
    {"status": "working", ...}; repeat the same call until status is "done"."""
    track = None
    if mode == "tracked":
        if not (pm_ra or pm_dec or parallax):
            raise HTTPException(422, "The tracked view needs a motion (pm_ra, pm_dec or parallax).")
        track = {"pm_ra": round(pm_ra, 1), "pm_dec": round(pm_dec, 1), "parallax": round(parallax, 2),
                 "epoch": config.MARKER_EPOCH}
    key = pipeline.request_key(ra, dec, fov, band, mode, track)
    path = config.find(f"frames/{key}/result.json")
    if path:
        result = json.loads(path.read_text())
        _maybe_refresh(key, (ra, dec, fov, band, mode), result, path, track)
        return result
    with _lock:
        job = _jobs.get(key)
        if job and job["status"] != "working":
            del _jobs[key]  # failures and incomplete answers are reported once; the next call tries again
            return job
        if not job:
            waiting = sum(j["status"] == "working" for j in _jobs.values())
            if waiting >= config.MAX_JOBS + config.MAX_QUEUED_JOBS:
                return {"status": "error", "message": BUSY}
            job = _jobs[key] = {"status": "working", "key": key, "stage": "queued", "done": 0, "total": 0,
                                "message": "Waiting for another position to finish" if waiting >= config.MAX_JOBS
                                else "Starting"}
            threading.Thread(target=_run, args=(key, (ra, dec, fov, band, mode), track), daemon=True).start()
    return job


@app.get("/api/resolve")
def resolve(name: str = Query(..., min_length=1, max_length=80)):
    """Sky position for an object name (SIMBAD via CDS Sesame), moved to today's date."""
    try:
        return resolver.resolve(name)
    except resolver.NotFound:
        raise HTTPException(404, "No object with that name was found.")
    except ArchiveError as exc:
        raise HTTPException(503, str(exc))


@app.get("/api/gaia")
def gaia(
    ra: float = Query(..., ge=0, le=360),
    dec: float = Query(..., ge=-90, le=90),
    fov: float = Query(config.FOV_DEFAULT_ARCMIN, ge=config.FOV_MIN_ARCMIN, le=config.FOV_MAX_ARCMIN),
):
    """Gaia DR3 stars around a position: 2016.0 positions and proper motions (mas/yr)."""
    try:
        return overlays.gaia_stars(ra, dec, fov)
    except ArchiveError as exc:
        raise HTTPException(503, str(exc))


@app.get("/api/catwise")
def catwise(
    ra: float = Query(..., ge=0, le=360),
    dec: float = Query(..., ge=-90, le=90),
    fov: float = Query(config.FOV_DEFAULT_ARCMIN, ge=config.FOV_MIN_ARCMIN, le=config.FOV_MAX_ARCMIN),
):
    """CatWISE2020 infrared sources around a position: MJD 57170 positions, motions in mas/yr."""
    try:
        return overlays.catwise_sources(ra, dec, fov)
    except ArchiveError as exc:
        raise HTTPException(503, str(exc))


@app.get("/api/frame/{key}/{name}.png")
def frame(key: str, name: str):
    if not re.fullmatch(r"[0-9a-f]{16}", key) or not re.fullmatch(r"\d{3}", name):
        raise HTTPException(404)
    path = config.find(f"frames/{key}/{name}.png")
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable"})
