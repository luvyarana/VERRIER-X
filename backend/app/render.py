"""Turn aligned images into PNG frames with one shared brightness scale."""

import io

import numpy as np
from PIL import Image


def sample_pixels(frames: list[np.ndarray], limit: int) -> np.ndarray:
    """At most about `limit` finite pixel values, taken evenly from every frame.

    The brightness scale only needs a percentile, and copying every pixel of up to 72
    frames (about 75 MB at 512 x 512) to find it was one of the memory peaks.
    """
    per_frame = max(1, limit // max(1, len(frames)))
    parts = []
    for f in frames:
        values = f[np.isfinite(f)]
        step = max(1, values.size // per_frame)
        parts.append(values[::step])
    return np.concatenate(parts) if parts else np.array([], dtype="f4")


def stretch_limits(frames: list[np.ndarray], noise: float, sample_size: int = 1_000_000) -> tuple[float, float, float]:
    """(low, high, soft) shared by all frames, so brightness is comparable between them."""
    sample = sample_pixels(frames, sample_size)
    if sample.size == 0:
        return 0.0, 1.0, 1.0
    if not noise > 0:
        noise = float(np.std(sample)) or 1.0
    low = -1.5 * noise
    high = max(float(np.percentile(sample, 99.8)), 10 * noise)
    return low, high, 3 * noise


def to_png(frame: np.ndarray, low: float, high: float, soft: float) -> bytes:
    """8-bit greyscale PNG, asinh stretch, north up (FITS row 0 is the bottom row)."""
    scaled = np.arcsinh((frame - low) / soft) / np.arcsinh((high - low) / soft)
    pixels = np.where(np.isfinite(scaled), np.clip(scaled, 0, 1) * 255, 0).astype("u1")
    buf = io.BytesIO()
    Image.fromarray(pixels[::-1], mode="L").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def to_png_signed(frame: np.ndarray, limit: float, soft: float) -> bytes:
    """PNG of a difference image: mid-grey is no change, white is brighter, black is fainter.
    Pixels with no data are mid-grey."""
    scaled = 0.5 + 0.5 * np.arcsinh(frame / soft) / np.arcsinh(limit / soft)
    pixels = (np.where(np.isfinite(scaled), np.clip(scaled, 0, 1), 0.5) * 255).astype("u1")
    buf = io.BytesIO()
    Image.fromarray(pixels[::-1], mode="L").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
