"""Forced PSF photometry on native SPHEREx pixels.

The movie frames are resampled onto a finer grid for display, which smooths the noise
and makes a per-pixel noise estimate too small. Photometry is therefore done here on the
original pixels of each exposure, with the mission's own PSF and VARIANCE:

1. Read a small native cutout of IMAGE, FLAGS and VARIANCE around the position.
2. Read the effective PSF (EPSF extension) for the part of the detector the source is on.
3. Fit, by weighted linear least squares, a constant sky plus one PSF per source at
   positions fixed in advance (from a catalogue, moved to the date of the exposure).
   Flagged and blank pixels get zero weight.
4. Per visit, combine the exposures with inverse-variance weights.

Fluxes are in millijansky (mJy). Positions in the fit are fixed: this measures how
bright something is at a predicted place, it does not search for it.
"""

import math
from dataclasses import dataclass

import numpy as np
from astropy.coordinates import get_body_barycentric
from astropy.time import Time
from astropy.wcs.utils import proj_plane_pixel_area
from scipy.ndimage import map_coordinates

from . import archive, prepare

BLOCK = archive.BLOCK
EPSF_SIZE = 33
EPSF_OVERSAMPLE = 5
MAS_PER_DEG = 3.6e6

# Pixels with these flags are not used in the fit. SOURCE (a known star is there) is fine.
EXCLUDE = prepare.BAD | prepare.SATURATED


# ---------------------------------------------------------------- positions

@dataclass(frozen=True)
class Astrometry:
    """Position at `epoch` (Julian year) with proper motion and parallax, in degrees and mas."""

    ra: float
    dec: float
    epoch: float
    pmra: float = 0.0       # mas/yr, already multiplied by cos(dec)
    pmdec: float = 0.0      # mas/yr
    parallax: float = 0.0   # mas

    def at(self, mjd: float) -> tuple[float, float]:
        """Astrometric (ICRS, no aberration) position seen from Earth at time `mjd`.

        Linear proper motion from `epoch`, plus the annual parallax computed from the
        barycentric position of the Earth. SPHEREx is in low Earth orbit; the extra
        parallax from its 7000 km orbit is below a milliarcsecond for any star.
        """
        t = Time(mjd, format="mjd", scale="tdb")
        years = t.jyear - self.epoch
        dec = self.dec + self.pmdec * years / MAS_PER_DEG
        ra = self.ra + self.pmra * years / MAS_PER_DEG / math.cos(math.radians(self.dec))
        if self.parallax:
            earth = get_body_barycentric("earth", t).xyz.to_value("AU")
            x, y, z = (float(v) for v in earth)
            a, d = math.radians(ra), math.radians(dec)
            d_ra = self.parallax * (x * math.sin(a) - y * math.cos(a))            # mas, times cos(dec)
            d_dec = self.parallax * (x * math.cos(a) * math.sin(d) + y * math.sin(a) * math.sin(d) - z * math.cos(d))
            ra += d_ra / MAS_PER_DEG / math.cos(d)
            dec += d_dec / MAS_PER_DEG
        return ra % 360, dec


# ---------------------------------------------------------------- effective PSF

_epsf_cache: dict[tuple, np.ndarray] = {}


def _extensions(url: str) -> dict[str, tuple]:
    """{EXTNAME: (header, data_start)} for every extension, read from the headers only."""
    out, offset = {}, BLOCK
    while True:
        try:
            hdr, length = archive.read_header(url, offset)
        except Exception:
            break
        name = hdr.get("EXTNAME", "").strip()
        out[name] = (hdr, offset + length)
        offset = offset + length + ((archive.data_size(hdr) + BLOCK - 1) // BLOCK) * BLOCK
        if name == "WCS-WAVE":
            break
    return out


def epsf_row(hdr, raw: bytes) -> dict:
    """Decode one row of the EPSF table."""
    fields = {}
    pos = 0
    for i in range(1, hdr["TFIELDS"] + 1):
        form, name = hdr[f"TFORM{i}"].strip(), hdr[f"TTYPE{i}"].strip()
        count = int(form[:-1] or 1)
        kind = form[-1]
        dtype, size = {"J": (">i4", 4), "E": (">f4", 4), "D": (">f8", 8)}[kind]
        values = np.frombuffer(raw, dtype=dtype, count=count, offset=pos)
        fields[name] = values.reshape(EPSF_SIZE, EPSF_SIZE) if name == "EPSF" else values[0].item()
        pos += count * size
    return fields


_layout_cache: dict[tuple, tuple] = {}


def _layout(url: str, hdr, start: int, calib: str) -> tuple[int, int, float, float, float, float]:
    """(columns, rows, x_edge, y_edge, zone_width, zone_height) of the EPSF zone grid.

    The zones tile the detector uniformly, x fastest, but the grid is not always square
    (detector 3 uses 11 x 41 zones). The first and last rows give the layout.
    """
    key = (calib, hdr.get("DETECTOR"))
    if key not in _layout_cache:
        row_len, n = hdr["NAXIS1"], hdr["NAXIS2"]
        first = archive.read_range(url, start, 40)
        last = archive.read_range(url, start + (n - 1) * row_len, 40)
        xc, yc, xw, yh = (float(v) for v in np.frombuffer(first, ">f4", 4, 8))
        bx_last, by_last = (int(v) for v in np.frombuffer(last, ">i4", 2, 0))
        cols, rows = bx_last + 1, by_last + 1
        if cols * rows != n:
            raise archive.ArchiveError("unexpected EPSF layout")
        _layout_cache[key] = (cols, rows, xc - xw / 2, yc - yh / 2, xw, yh)
    return _layout_cache[key]


def read_epsf(url: str, x: float, y: float, extensions: dict | None = None) -> tuple[np.ndarray, dict]:
    """The effective PSF of the detector zone that contains 0-based pixel (x, y).

    Each PSF is 33 x 33 samples at 5 samples per native pixel, centred on sample 16, in
    the same orientation as the IMAGE array (checked by fitting isolated Gaia stars: the
    stored orientation fits better than its mirror image in 29 of 32 cases on detector 6).
    It is the same calibration for every file of a detector, so zones are cached.
    """
    extensions = extensions or _extensions(url)
    hdr, start = extensions["EPSF"]
    calib = next((str(h) for h in hdr.get("HISTORY", []) if "epsf_" in str(h)), url)
    cols, rows, x_edge, y_edge, width, height = _layout(url, hdr, start, calib)
    bx = min(cols - 1, max(0, int((x - x_edge) // width)))
    by = min(rows - 1, max(0, int((y - y_edge) // height)))
    key = (calib, hdr.get("DETECTOR"), bx, by)
    if key not in _epsf_cache:
        row_len = hdr["NAXIS1"]
        row = epsf_row(hdr, archive.read_range(url, start + (by * cols + bx) * row_len, row_len))
        if (row["BINX"], row["BINY"]) != (bx, by):
            raise archive.ArchiveError("EPSF zone does not match its position in the table")
        _epsf_cache[key] = (row["EPSF"].astype("f8"), {k: v for k, v in row.items() if k != "EPSF"})
    return _epsf_cache[key]


def psf_image(epsf: np.ndarray, shape: tuple[int, int], x: float, y: float) -> np.ndarray:
    """The PSF of a source at (x, y), sampled at the centres of a `shape` pixel grid.

    An effective PSF already includes the pixel response, so it is sampled, not
    integrated. The result sums to about 1 over the pixels it covers.
    """
    ny, nx = shape
    yy, xx = np.mgrid[0:ny, 0:nx]
    c = (EPSF_SIZE - 1) / 2
    sx = c + (xx - x) * EPSF_OVERSAMPLE
    sy = c + (yy - y) * EPSF_OVERSAMPLE
    values = map_coordinates(epsf, [sy.ravel(), sx.ravel()], order=3, mode="constant", cval=0.0)
    norm = epsf.sum() / EPSF_OVERSAMPLE**2
    return values.reshape(shape) / norm


# ---------------------------------------------------------------- the fit

@dataclass
class Fit:
    flux: np.ndarray       # per source, mJy
    error: np.ndarray      # per source, mJy (from VARIANCE)
    sky: float             # MJy/sr
    chi2: float
    dof: int
    n_pixels: int


def fit_sources(image, variance, usable, psfs: list[np.ndarray], pixel_sr: float) -> Fit:
    """Weighted least squares: image = sky + sum(a_i * psf_i). Returns fluxes in mJy."""
    w = np.where(usable & np.isfinite(image) & np.isfinite(variance) & (variance > 0), 1.0 / np.where(variance > 0, variance, 1), 0.0)
    keep = w > 0
    columns = [np.ones(int(keep.sum()))] + [p[keep] for p in psfs]
    a = np.stack(columns, axis=1)
    sw = np.sqrt(w[keep])
    aw, bw = a * sw[:, None], image[keep] * sw
    if keep.sum() <= a.shape[1]:
        raise ValueError("too few usable pixels")
    coef, *_ = np.linalg.lstsq(aw, bw, rcond=None)
    cov = np.linalg.inv(aw.T @ aw)
    resid = bw - aw @ coef
    to_mjy = pixel_sr * 1e9  # MJy/sr * sr -> MJy -> mJy
    return Fit(
        flux=coef[1:] * to_mjy,
        error=np.sqrt(np.diag(cov)[1:]) * to_mjy,
        sky=float(coef[0]),
        chi2=float(resid @ resid),
        dof=int(keep.sum() - a.shape[1]),
        n_pixels=int(keep.sum()),
    )


@dataclass
class Exposure:
    """Native pixels of one exposure around a position, ready for fitting."""

    id: str
    mjd: float
    date: str
    detector: int
    wavelength_um: float | None
    image: np.ndarray
    variance: np.ndarray
    usable: np.ndarray
    wcs: object            # WCS of the cutout array
    epsf: np.ndarray
    pixel_sr: float

    def to_pixel(self, ra: float, dec: float) -> tuple[float, float]:
        x, y = self.wcs.world_to_pixel_values(ra, dec)
        return float(x), float(y)


def load(exposure: dict, ra: float, dec: float, half: int = 12) -> Exposure:
    """Read IMAGE, FLAGS, VARIANCE and the local EPSF around (ra, dec) from one file."""
    url = exposure["url"]
    ext = _extensions(url)
    cut = archive.cutout(url, ra, dec, half, wanted=("IMAGE", "FLAGS", "VARIANCE"))
    hdr = cut["header"]
    x0, x1, y0, y1 = cut["box"]
    full = archive.celestial_wcs(hdr)
    epsf, _zone = read_epsf(url, *cut["target_xy"], extensions=ext)
    pixel_sr = float(proj_plane_pixel_area(full)) * (math.pi / 180) ** 2   # deg^2 -> sr
    wave, _ = archive.wavelength_at(archive.wave_table(url, exposure["detector"]), *cut["target_xy"])
    return Exposure(
        id=exposure.get("id", ""),
        mjd=float(hdr.get("MJD-AVG", exposure["mjd"])),
        date=str(hdr.get("DATE-AVG", "")),
        detector=exposure["detector"],
        wavelength_um=wave,
        image=cut["IMAGE"].astype("f8"),
        variance=cut["VARIANCE"].astype("f8"),
        usable=(cut["FLAGS"] & EXCLUDE) == 0,
        wcs=full[y0:y1, x0:x1],
        epsf=epsf,
        pixel_sr=pixel_sr,
    )


def forced_fit(data: Exposure, positions: list[tuple[float, float]], centre: tuple[float, float],
               radius: int = 5) -> Fit:
    """Fit sky + one PSF per (x, y) in `positions`, using the pixels within `radius` of `centre`.

    Positions are in cutout pixels. Only a small box is used so that unmodelled stars
    further away do not enter the fit.
    """
    ny, nx = data.image.shape
    cx, cy = int(round(centre[0])), int(round(centre[1]))
    xa, xb, ya, yb = max(0, cx - radius), min(nx, cx + radius + 1), max(0, cy - radius), min(ny, cy + radius + 1)
    if xb - xa < radius + 1 or yb - ya < radius + 1:
        raise ValueError("position too close to the edge of the detector")
    image, variance, usable = (a[ya:yb, xa:xb] for a in (data.image, data.variance, data.usable))
    psfs = [psf_image(data.epsf, image.shape, x - xa, y - ya) for x, y in positions]
    return fit_sources(image, variance, usable, psfs, data.pixel_sr)


def combine(values: np.ndarray, errors: np.ndarray) -> dict:
    """Inverse-variance mean. The error is scaled up by sqrt(reduced chi-squared) when the
    exposures scatter more than their error bars allow (never scaled down)."""
    values, errors = np.asarray(values, float), np.asarray(errors, float)
    ok = np.isfinite(values) & np.isfinite(errors) & (errors > 0)
    values, errors = values[ok], errors[ok]
    if values.size == 0:
        return {"flux": None, "error": None, "snr": None, "n": 0, "chi2_red": None}
    w = 1 / errors**2
    mean = float(np.sum(w * values) / np.sum(w))
    err = float(1 / math.sqrt(np.sum(w)))
    chi2_red = float(np.sum(w * (values - mean) ** 2) / (values.size - 1)) if values.size > 1 else 1.0
    err *= math.sqrt(max(1.0, chi2_red))
    return {"flux": mean, "error": err, "snr": mean / err, "n": int(values.size), "chi2_red": chi2_red}
