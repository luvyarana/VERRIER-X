"""Clean one cutout for display: remove the background and repair unusable pixels."""

import warnings

import numpy as np
from scipy.ndimage import binary_dilation

# Mask planes from the FLAGS header (MSKNnnnn keywords): name -> bit number.
FLAG_BITS = {
    "TRANSIENT": 0, "OVERFLOW": 1, "SUR_ERROR": 2, "NONFUNC": 6, "DICHROIC": 7, "MISSING_DATA": 9,
    "HOT": 10, "COLD": 11, "FULLSAMPLE": 12, "PHANMISS": 14, "NONLINEAR": 15, "PERSIST": 17,
    "OUTLIER": 19, "CROSSTALK": 20, "SOURCE": 21, "GHOST": 22, "GHOST_FPA": 23, "GHOST_EXT": 24,
    "STREAK": 25, "BLOOM": 26, "SNOWBALL": 27, "HALO": 28,
}


def _mask(*names: str) -> int:
    return sum(1 << FLAG_BITS[n] for n in names)


# Pixels whose value cannot be trusted. SOURCE (bit 21) only marks a known star and is
# never bad. OUTLIER is left alone on purpose: a moving object could be flagged as one.
BAD = _mask("TRANSIENT", "SUR_ERROR", "NONFUNC", "MISSING_DATA", "HOT", "COLD", "PHANMISS", "SNOWBALL")
# Pixels lost because the star was too bright; these are repaired as bright, not as sky.
SATURATED = _mask("OVERFLOW", "NONLINEAR")


def flag_names(value: int) -> list[str]:
    return [name for name, bit in FLAG_BITS.items() if value >> bit & 1]


def flag_fractions(flags: np.ndarray) -> dict[str, float]:
    """Share of pixels carrying each flag (only flags that occur), e.g. {"SOURCE": 0.31}."""
    out = {}
    for name, bit in FLAG_BITS.items():
        share = round(float(np.mean((flags >> bit) & 1)), 4)
        if share > 0:
            out[name] = share
    return out


def background(image: np.ndarray, usable: np.ndarray) -> tuple[float, float]:
    """Sigma-clipped median and noise (from the median absolute deviation) of the sky."""
    values = image[usable]
    if values.size == 0:
        return 0.0, 0.0
    med, sigma = float(np.median(values)), 0.0
    for _ in range(4):
        sigma = 1.4826 * float(np.median(np.abs(values - med)))
        keep = np.abs(values - med) < 3 * sigma
        if sigma == 0 or keep.all():
            break
        values = values[keep]
        med = float(np.median(values))
    return med, sigma


# The eight neighbours of a pixel, as (dy, dx) offsets.
_OFFSETS = [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0)]


def fill(image: np.ndarray, holes: np.ndarray, bright: np.ndarray, rounds: int = 4) -> np.ndarray:
    """Replace hole pixels from their neighbours: the largest neighbour where `bright`
    is set (cores of saturated stars), the median neighbour elsewhere.

    Only the hole pixels are visited, so the memory used grows with the number of
    holes, not with the size of the image. Each round reads the values left by the
    previous round, so a hole is filled from the outside in.
    """
    out = image.astype("f4", copy=True)
    out[holes] = np.nan
    padded = np.pad(out, 1, constant_values=np.nan)  # padded[y + 1, x + 1] is out[y, x]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for _ in range(rounds):
            ys, xs = np.nonzero(np.isnan(out) & holes)
            if ys.size == 0:
                break
            near = np.stack([padded[ys + 1 + dy, xs + 1 + dx] for dy, dx in _OFFSETS])
            value = np.where(bright[ys, xs], np.nanmax(near, axis=0), np.nanmedian(near, axis=0))
            out[ys, xs] = value
            padded[ys + 1, xs + 1] = value
    return out


def prepare(image: np.ndarray, flags: np.ndarray) -> tuple[np.ndarray, dict]:
    """Background-subtracted, repaired image plus a few numbers about it."""
    finite = np.isfinite(image)
    bad = (flags & BAD) != 0
    saturated = (flags & SATURATED) != 0
    bg, noise = background(image, finite & ~bad & ~saturated)
    holes = ~finite | bad | saturated
    # A blank pixel touching a saturated one is part of the same blown-out core.
    core = saturated | (~finite & binary_dilation(saturated, structure=np.ones((3, 3), bool)))
    clean = fill(image - bg, holes, core)
    return clean, {
        "background": bg,
        "noise": noise,
        "bad_fraction": float(np.mean(~finite | bad)),
        "saturated_pixels": int(np.sum(core)),
    }
