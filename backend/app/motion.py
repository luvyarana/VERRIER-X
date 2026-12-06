"""Where a moving star is at a given time: linear proper motion plus annual parallax.

Used by the "tracked" view, which lines every exposure up on the star's predicted
position instead of on a fixed point of sky ("shift and stack"). SPHEREx orbits the
Earth, so the Earth's position stands in for the telescope's; the difference is far
below a pixel for any star.
"""

import math

from astropy.coordinates import get_body_barycentric
from astropy.time import Time

MAS_PER_DEG = 3.6e6
DAYS_PER_YEAR = 365.25
J2000_MJD = 51544.5


def year_of(mjd: float) -> float:
    """Julian year (2026.0 is the start of 2026)."""
    return 2000.0 + (mjd - J2000_MJD) / DAYS_PER_YEAR


def position_at(ra: float, dec: float, pm_ra: float, pm_dec: float, parallax: float, mjd: float,
                epoch: float = 2026.0) -> tuple[float, float]:
    """Position (deg) at `mjd` of a star that was at (ra, dec) at `epoch`, seen from Earth.

    pm_ra is the motion in right ascension times cos(dec), and pm_dec the motion in
    declination, both in milliarcseconds per year; parallax is in milliarcseconds.
    (ra, dec) is taken to be the position as seen at `epoch`, so the parallax shift is
    measured relative to the shift at that moment.
    """
    years = year_of(mjd) - epoch
    east = pm_ra * years
    north = pm_dec * years
    if parallax:
        e1, n1 = _parallax_shift(ra, dec, parallax, mjd)
        e0, n0 = _parallax_shift(ra, dec, parallax, J2000_MJD + (epoch - 2000.0) * DAYS_PER_YEAR)
        east += e1 - e0
        north += n1 - n0
    new_dec = dec + north / MAS_PER_DEG
    new_ra = ra + east / MAS_PER_DEG / math.cos(math.radians(dec))
    return new_ra % 360, max(-90.0, min(90.0, new_dec))


def _parallax_shift(ra: float, dec: float, parallax: float, mjd: float) -> tuple[float, float]:
    """Parallax displacement (east, north) in milliarcseconds at `mjd`."""
    x, y, z = get_body_barycentric("earth", Time(mjd, format="mjd", scale="tdb")).xyz.to_value("AU")
    a, d = math.radians(ra), math.radians(dec)
    east = parallax * (x * math.sin(a) - y * math.cos(a))
    north = parallax * (x * math.cos(a) * math.sin(d) + y * math.sin(a) * math.sin(d) - z * math.cos(d))
    return float(east), float(north)


def separation_arcsec(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Small-angle separation of two positions, in arcseconds."""
    d_ra = (a[0] - b[0] + 180) % 360 - 180
    return math.hypot(d_ra * math.cos(math.radians((a[1] + b[1]) / 2)), a[1] - b[1]) * 3600
