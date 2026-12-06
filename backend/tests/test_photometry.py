"""Offline tests for forced PSF photometry (no network)."""

import math

import numpy as np

from app import photometry as ph


def gaussian_epsf(fwhm_px=1.6):
    """A 33 x 33 effective PSF at 5 samples per native pixel, like the EPSF extension."""
    c = (ph.EPSF_SIZE - 1) / 2
    yy, xx = np.mgrid[0 : ph.EPSF_SIZE, 0 : ph.EPSF_SIZE]
    sigma = fwhm_px * ph.EPSF_OVERSAMPLE / 2.3548
    return np.exp(-((xx - c) ** 2 + (yy - c) ** 2) / (2 * sigma**2))


def test_psf_image_sums_to_one_and_is_centred():
    psf = ph.psf_image(gaussian_epsf(), (15, 15), 7.3, 6.8)
    assert abs(psf.sum() - 1) < 0.01
    yy, xx = np.mgrid[0:15, 0:15]
    assert abs((psf * xx).sum() - 7.3) < 0.02 and abs((psf * yy).sum() - 6.8) < 0.02


def test_forced_fit_recovers_flux_and_honest_errors():
    rng = np.random.default_rng(0)
    epsf, shape, sigma = gaussian_epsf(), (11, 11), 0.05
    pixel_sr = (6.15 / 206265) ** 2
    true = 0.002  # amplitude in MJy/sr * pixel
    truth_mjy = true * pixel_sr * 1e9
    pulls = []
    for _ in range(400):
        x, y = 5 + rng.uniform(-0.5, 0.5), 5 + rng.uniform(-0.5, 0.5)
        image = 0.3 + true * ph.psf_image(epsf, shape, x, y) + rng.normal(0, sigma, shape)
        fit = ph.fit_sources(image, np.full(shape, sigma**2), np.ones(shape, bool), [ph.psf_image(epsf, shape, x, y)], pixel_sr)
        pulls.append((fit.flux[0] - truth_mjy) / fit.error[0])
    pulls = np.array(pulls)
    assert abs(pulls.mean()) < 0.15       # unbiased
    assert 0.9 < pulls.std() < 1.1        # error bars match the scatter


def test_flagged_pixels_are_ignored():
    epsf, shape = gaussian_epsf(), (11, 11)
    image = 2.0 * ph.psf_image(epsf, shape, 5, 5)
    image[5, 5] = 1e6  # a cosmic-ray hit on the peak
    usable = np.ones(shape, bool)
    usable[5, 5] = False
    fit = ph.fit_sources(image, np.full(shape, 1e-4), usable, [ph.psf_image(epsf, shape, 5, 5)], 1e-9)
    assert abs(fit.flux[0] / 1e-9 / 1e9 - 2.0) < 0.01


def test_parallax_and_proper_motion():
    star = ph.Astrometry(ra=100.0, dec=0.0, epoch=2016.0, pmra=1000.0, pmdec=-500.0)
    ra, dec = star.at(57388.5 + 365.25 * 2)  # 2018.0 (MJD 57388.5 is 2016.0)
    assert abs((ra - 100.0) * 3600 - 2.0) < 0.01 and abs(dec * 3600 + 1.0) < 0.01
    near = ph.Astrometry(ra=100.0, dec=0.0, epoch=2016.0, parallax=500.0)
    shifts = []
    for day in range(0, 366, 15):
        r, d = near.at(57388.5 + day)
        shifts.append(math.hypot((r - 100.0) * 3600, d * 3600))
    assert max(shifts) <= 0.5 + 1e-3 and max(shifts) > 0.45  # an ellipse of semi-major axis = parallax


def test_combine_scales_up_errors_when_exposures_disagree():
    agree = ph.combine([1.0, 1.0, 1.0, 1.0], [0.5, 0.5, 0.5, 0.5])
    assert abs(agree["error"] - 0.25) < 1e-9 and abs(agree["snr"] - 4) < 1e-9
    scatter = ph.combine([0.0, 2.0, 0.0, 2.0], [0.1, 0.1, 0.1, 0.1])
    assert scatter["error"] > 0.05 * 3
