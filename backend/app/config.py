"""Settings for the backend. A new data release is added by editing COLLECTIONS."""

import os
from pathlib import Path

# IRSA image-search collections, in order of preference (first wins on duplicates).
COLLECTIONS = ["spherex_dr1", "spherex_dr1_deep", "spherex_qr3", "spherex_qr3_deep"]

SIA_URL = "https://irsa.ipac.caltech.edu/SIA"
IRSA_PREFIX = "https://irsa.ipac.caltech.edu/ibe/data/spherex/"
S3_PREFIX = "https://nasa-irsa-spherex.s3.us-east-1.amazonaws.com/"

CACHE_DIR = Path(os.environ.get("VERRIER_CACHE", Path(__file__).resolve().parents[1] / "cache"))

# Starter cache shipped inside the image: search results and finished frames for the
# test targets. It is read-only and survives restarts; CACHE_DIR is checked first.
SEED_DIR = Path(os.environ.get("VERRIER_SEED", Path(__file__).resolve().parents[1] / "seed"))


def find(relative: str) -> Path | None:
    """Path of a cached file, looking in the live cache and then the starter cache."""
    for base in (CACHE_DIR, SEED_DIR):
        if (base / relative).exists():
            return base / relative
    return None


# Positions (epoch 2026.0) whose frames ship in the starter cache. A request within
# 2 arcseconds of one of them (a third of a SPHEREx pixel) is moved onto it.
MARKER_EPOCH = 2026.0
KNOWN_POSITIONS = [
    (269.44627, 4.76819),    # Barnard's Star
    (331.09636, -56.80058),  # Epsilon Indi B
    (133.75969, -7.24223),   # WISE 0855
    (76.9563, 30.4014),      # RW Aurigae
    (248.1675, 66.755),      # R Draconis
]


def snap_to_known(ra: float, dec: float, tolerance_arcsec: float = 2.0) -> tuple[float, float]:
    import math

    for kra, kdec in KNOWN_POSITIONS:
        d_ra = (ra - kra) * math.cos(math.radians(kdec)) * 3600
        if math.hypot(d_ra, (dec - kdec) * 3600) <= tolerance_arcsec:
            return kra, kdec
    return ra, dec


SEARCH_RADIUS_DEG = 0.003      # the target itself must be inside the exposure
SEARCH_TTL_DAYS = 7            # how long a cached search result is trusted
MAX_BACKGROUND_JOBS = 2        # no background re-check of a cached result while this many jobs run
SEARCH_TRIES = 4

PIXEL_ARCSEC = 6.14            # native SPHEREx pixel size (used for sizing only)
OVERSAMPLE = 3                 # output pixels per native pixel at small fields of view
MAX_OUTPUT_PX = 512
FOV_MIN_ARCMIN, FOV_MAX_ARCMIN, FOV_DEFAULT_ARCMIN = 2.0, 60.0, 10.0

MAX_EXPOSURES = 72             # most frames returned for one request
MIN_COVERAGE = 0.5             # drop frames that cover less than this share of the field
WORKERS = 16                   # cutouts downloaded at once (waiting on the network costs no memory)
# Cutouts cleaned and resampled at once. Each one needs up to about 90 MB while it is worked
# on (60-arcminute field), so this, not WORKERS, sets the peak memory. 1 suits a small server
# such as Render's free plan (512 MB, a fraction of one CPU); raise it on a bigger machine.
COMPUTE_WORKERS = int(os.environ.get("VERRIER_COMPUTE_WORKERS", 1))
# Cutouts held at once, downloaded or waiting to be cleaned. Without this limit, downloads
# that finish faster than the cleaning pile up (about 6 MB each at 60 arcminutes).
IN_FLIGHT = int(os.environ.get("VERRIER_IN_FLIGHT", 6))
# Requests built at once, and how many more may wait in line before new ones are turned away.
MAX_JOBS = int(os.environ.get("VERRIER_MAX_JOBS", 1))
MAX_QUEUED_JOBS = int(os.environ.get("VERRIER_MAX_QUEUED_JOBS", 8))
STRETCH_SAMPLE = 1_000_000     # pixel values sampled to set the shared brightness scale (4 MB)
SEASON_GAP_DAYS = 30           # a longer gap starts a new season
MAX_PM_MAS = 60_000            # fastest motion a "tracked" request accepts (60 arcsec/yr)
MAX_TRACK_ARCSEC = 600         # furthest a "tracked" request may follow an object across its dates
MIN_TRACK_GAP_PX = 2           # an object must move this far between visits before the fixed sky is removed
MAX_PM_MAS = 60_000            # fastest motion a "tracked" request accepts (60 arcsec/yr)
MAX_TRACK_ARCSEC = 600         # furthest a "tracked" request may follow an object across its dates

PIPELINE_VERSION = "1"         # bump to invalidate cached frames
