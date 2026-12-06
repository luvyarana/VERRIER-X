"""Known sources around a position, for the marker overlays.

Gaia DR3 (ESA) marks stars. It is read with a TAP query, first from the GAVO mirror
in Heidelberg and then from ESA's own archive. Each star comes with its 2016.0
position and proper motion; the page moves it to the date of each frame.

CatWISE2020 (Marocco et al. 2021, ApJS 253, 8) marks infrared sources, read from
IRSA's TAP service. It is there for what Gaia cannot see: cold brown dwarfs such as
WISE 0855-0714 are far too faint in Gaia's optical band but bright at 4.6 um, close
to SPHEREx's longest wavelengths. Positions are at MJD 57170 (2015.405) and motions
come from the catalogue's motion fit. Both catalogues are cached on disk.
"""

import csv
import io
import json
import time

import requests

from . import config
from .archive import ArchiveError, _write_atomic

GAIA_EPOCH = 2016.0
MAX_STARS = 400
CATWISE_EPOCH_MJD = 57170.0          # 2015 May 28, the reference epoch of the CatWISE2020 motion fit
CATWISE_EPOCH = 2015.405
CATWISE_LIMIT_W2 = 16.5              # mag; deeper sources are below what SPHEREx shows in a cutout
CATWISE_SERVICE = "https://irsa.ipac.caltech.edu/TAP/sync"
CATWISE_TABLE = "catwise_2020"
SERVICES = [
    ("https://dc.g-vo.org/tap/sync", "gaia.dr3lite"),
    ("https://gea.esac.esa.int/tap-server/tap/sync", "gaiadr3.gaia_source"),
]


def _number(text: str) -> float | None:
    try:
        value = float(text)
        return value if value == value else None  # NaN -> None
    except (TypeError, ValueError):
        return None


def _query(url: str, table: str, ra: float, dec: float, radius: float, limit_mag: float) -> list[dict]:
    adql = (
        f"SELECT TOP {MAX_STARS} source_id, ra, dec, pmra, pmdec, parallax, phot_g_mean_mag FROM {table} "
        f"WHERE 1=CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {radius:.5f})) "
        f"AND phot_g_mean_mag < {limit_mag:.1f} ORDER BY phot_g_mean_mag"
    )
    r = requests.post(url, data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": adql}, timeout=40)
    r.raise_for_status()
    rows = list(csv.DictReader(io.StringIO(r.text)))
    if rows and "source_id" not in rows[0]:
        raise ValueError("unexpected answer from the Gaia service")
    stars = []
    for row in rows:
        star = {
            "id": row["source_id"],
            "ra": _number(row["ra"]),
            "dec": _number(row["dec"]),
            "pmra": _number(row["pmra"]) or 0.0,     # mas/yr, already multiplied by cos(dec)
            "pmdec": _number(row["pmdec"]) or 0.0,   # mas/yr
            "parallax": _number(row["parallax"]),
            "g": _number(row["phot_g_mean_mag"]),
        }
        if star["ra"] is not None and star["dec"] is not None:
            stars.append(star)
    return stars


def gaia_stars(ra: float, dec: float, fov_arcmin: float, limit_mag: float = 17.0) -> dict:
    """Up to MAX_STARS brightest Gaia stars around (ra, dec), brightest first.

    The search circle covers the corners of the field plus a margin, so that a fast
    star which was outside the field in 2016 but is inside it now is still found.
    """
    radius = fov_arcmin / 60 * 0.75 + 0.04
    name = f"gaia/{ra:.4f}_{dec:.4f}_{fov_arcmin:.1f}.json"
    known = config.find(name)
    if known:
        return json.loads(known.read_text())
    last = "no attempt"
    for url, table in SERVICES:
        for attempt in range(2):
            try:
                stars = _query(url, table, ra, dec, radius, limit_mag)
                result = {"epoch": GAIA_EPOCH, "catalogue": "Gaia DR3", "radius_deg": round(radius, 4),
                          "limit_mag": limit_mag, "stars": stars}
                _write_atomic(config.CACHE_DIR / name, json.dumps(result).encode())
                return result
            except (requests.RequestException, ValueError, KeyError) as exc:
                last = type(exc).__name__
                time.sleep(1 + attempt)
    raise ArchiveError(f"The Gaia catalogue could not be reached ({last}).")


def _catwise_query(ra: float, dec: float, radius: float, limit_w2: float, motion_fit: bool) -> list[dict]:
    # ra_pm / dec_pm are the motion-fit positions at MJD 57170, which go with pmra / pmdec.
    # ra / dec are the stationary-fit positions; they are the fallback if the motion-fit
    # columns are not served.
    position = "ra_pm, dec_pm" if motion_fit else "ra, dec"
    adql = (
        f"SELECT TOP {MAX_STARS} source_name, {position}, pmra, pmdec, w1mpro, w2mpro FROM {CATWISE_TABLE} "
        f"WHERE 1=CONTAINS(POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, {radius:.5f})) "
        f"AND w2mpro < {limit_w2:.1f} ORDER BY w2mpro"
    )
    r = requests.post(CATWISE_SERVICE, data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": adql},
                      timeout=40)
    r.raise_for_status()
    rows = list(csv.DictReader(io.StringIO(r.text)))
    if rows and "source_name" not in rows[0]:
        raise ValueError("unexpected answer from the CatWISE service")
    ra_col, dec_col = ("ra_pm", "dec_pm") if motion_fit else ("ra", "dec")
    sources = []
    for row in rows:
        pmra, pmdec = _number(row.get("pmra")), _number(row.get("pmdec"))
        source = {
            "id": row["source_name"].strip(),
            "ra": _number(row.get(ra_col)),
            "dec": _number(row.get(dec_col)),
            # The catalogue gives arcsec/yr, with cos(dec) already applied to the RA motion.
            # Stored in mas/yr so the page moves these exactly like Gaia stars.
            "pmra": round(pmra * 1000, 1) if pmra is not None else 0.0,
            "pmdec": round(pmdec * 1000, 1) if pmdec is not None else 0.0,
            "w1": _number(row.get("w1mpro")),
            "w2": _number(row.get("w2mpro")),
        }
        if source["ra"] is not None and source["dec"] is not None:
            sources.append(source)
    return sources


def catwise_sources(ra: float, dec: float, fov_arcmin: float, limit_w2: float = CATWISE_LIMIT_W2) -> dict:
    """Up to MAX_STARS CatWISE2020 sources around (ra, dec), brightest at 4.6 um first.

    Uses the same search circle as gaia_stars. CatWISE motions carry systematic errors
    of a few tens of mas/yr (Marocco et al. 2021, section 6), which is far below a SPHEREx
    pixel over the few years the overlay spans.
    """
    radius = fov_arcmin / 60 * 0.75 + 0.04
    name = f"catwise/{ra:.4f}_{dec:.4f}_{fov_arcmin:.1f}.json"
    known = config.find(name)
    if known:
        return json.loads(known.read_text())
    last = "no attempt"
    for motion_fit in (True, False):
        for attempt in range(2):
            try:
                sources = _catwise_query(ra, dec, radius, limit_w2, motion_fit)
                result = {"epoch": CATWISE_EPOCH, "epoch_mjd": CATWISE_EPOCH_MJD, "catalogue": "CatWISE2020",
                          "positions": "motion fit" if motion_fit else "stationary fit",
                          "radius_deg": round(radius, 4), "limit_w2": limit_w2, "sources": sources}
                _write_atomic(config.CACHE_DIR / name, json.dumps(result).encode())
                return result
            except requests.HTTPError as exc:
                last = type(exc).__name__
                break  # a rejected query will not pass on a retry; try the other columns
            except (requests.RequestException, ValueError, KeyError) as exc:
                last = type(exc).__name__
                time.sleep(1 + attempt)
    raise ArchiveError(f"The CatWISE catalogue could not be reached ({last}).")
