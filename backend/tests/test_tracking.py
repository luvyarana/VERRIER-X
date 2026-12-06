"""Shift-and-stack ("tracked" view): motion model and the pipeline end to end."""

import json

import numpy as np
import pytest
from astropy.wcs import WCS

from app import archive, config, motion, pipeline, render

RA, DEC = 150.0, 20.0
EPOCH_MJD = motion.J2000_MJD + 26 * motion.DAYS_PER_YEAR  # 2026.0


def test_proper_motion_only():
    ra, dec = motion.position_at(RA, DEC, 3600.0, -7200.0, 0.0, EPOCH_MJD + motion.DAYS_PER_YEAR)
    assert (ra - RA) * np.cos(np.radians(DEC)) * 3600 == pytest.approx(3.6, abs=1e-6)
    assert (dec - DEC) * 3600 == pytest.approx(-7.2, abs=1e-6)
    assert motion.position_at(RA, DEC, 3600.0, -7200.0, 0.0, EPOCH_MJD) == pytest.approx((RA, DEC))


def test_parallax_matches_astropy():
    """The parallax shift agrees with astropy's full geocentric transformation."""
    from astropy import units as u
    from astropy.coordinates import GCRS, SkyCoord
    from astropy.time import Time
    from astropy.utils import iers

    iers.conf.auto_download = False
    for ra, dec, mjd in [(30.0, 10.0, 60800.0), (269.45, 4.77, 61000.0), (133.8, -7.2, 61100.0)]:
        t = Time(mjd, format="mjd", scale="tdb")
        near = SkyCoord(ra * u.deg, dec * u.deg, distance=2 * u.pc).transform_to(GCRS(obstime=t))
        far = SkyCoord(ra * u.deg, dec * u.deg, distance=1e9 * u.pc).transform_to(GCRS(obstime=t))
        east = (near.ra - far.ra).to_value(u.mas) * np.cos(np.radians(dec))
        north = (near.dec - far.dec).to_value(u.mas)
        e, n = motion._parallax_shift(ra, dec, 500.0, mjd)  # 2 pc is 500 mas
        assert e == pytest.approx(east, abs=5) and n == pytest.approx(north, abs=5)


def test_tracked_view_lines_up_a_moving_star(tmp_path, monkeypatch):
    """A faint star moving 45 arcseconds a year (23 arcseconds across the dates) sits on the centre of every tracked frame,
    and a bright fixed star cancels."""
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    pm_ra, pm_dec = 40000.0, -20000.0
    mjds = [60850.0 + 0.3 * i for i in range(6)] + [61040.0 + 0.3 * i for i in range(6)]
    n, rng = 90, np.random.default_rng(3)
    fixed = (RA + 30 / 3600 / np.cos(np.radians(DEC)), DEC - 20 / 3600)

    def exposure_wcs(angle):
        w = WCS(naxis=2)
        w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        w.wcs.crval = [RA, DEC]
        w.wcs.crpix = [n / 2 + 0.5, n / 2 + 0.5]
        s, a = config.PIXEL_ARCSEC / 3600, np.radians(angle)
        w.wcs.cd = [[-s * np.cos(a), s * np.sin(a)], [s * np.sin(a), s * np.cos(a)]]
        return w

    yy, xx = np.mgrid[:n, :n]

    def fake_cutout(exposure, ra, dec, half):
        w = exposure_wcs(exposure["angle"])
        image = rng.normal(0, 0.2, (n, n))
        mover = motion.position_at(RA, DEC, pm_ra, pm_dec, 0.0, exposure["mjd"])
        for (sra, sdec), peak in ((mover, 3.0), (fixed, 30.0)):
            x, y = w.world_to_pixel_values(sra, sdec)
            image += peak * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 2)
        hdr = w.to_header()
        return {"header": hdr.tostring(), "box": [0, n, 0, n], "target_xy": [n / 2, n / 2], "mjd": exposure["mjd"],
                "date": f"mjd{exposure['mjd']}", "wavelength_um": 4.5, "bandwidth_um": 0.05,
                "image": image.astype("f4"), "flags": np.zeros((n, n), "i4"), "cached": False}

    exposures = [{"id": f"e{i}", "detector": 6, "mjd": m, "angle": 37.0 * i, "url": "u", "irsa_url": "u",
                  "collection": "test"} for i, m in enumerate(mjds)]
    monkeypatch.setattr(archive, "search", lambda ra, dec: {"exposures": exposures, "errors": []})
    monkeypatch.setattr(archive, "fetch_cutout", fake_cutout)
    images = []
    monkeypatch.setattr(render, "to_png", lambda image, *a: images.append(image) or b"png")
    monkeypatch.setattr(render, "to_png_signed", lambda image, *a: images.append(image) or b"png")

    track = {"pm_ra": pm_ra, "pm_dec": pm_dec, "parallax": 0.0, "epoch": 2026.0}
    result = pipeline.build_frames(RA, DEC, 2.0, 6, "tracked", track=track)

    assert [f["id"] for f in result["frames"]] == ["tracked-season-0", "tracked-season-1", "tracked-all"]
    assert result["frames"][-1]["n_exposures"] == 12 and result["frames"][-1]["all_visits"]
    expected = np.hypot(pm_ra, pm_dec) / 1000 * (mjds[-1] - mjds[0]) / motion.DAYS_PER_YEAR
    assert result["track"]["moved_arcsec"] == pytest.approx(expected, abs=0.05)
    c = images[0].shape[0] // 2
    for image in images:
        centre = image[c - 2:c + 3, c - 2:c + 3].max()
        assert centre > 2.0                                   # the mover is on the centre pixel
    everything_else = images[-1].copy()
    everything_else[c - 6:c + 7, c - 6:c + 7] = np.nan
    assert np.nanmax(np.abs(everything_else)) < 1.5          # the fixed star (peak 30) cancels
    assert result["track"]["sky_removed"] and result["stretch"]["signed"]
    saved = json.loads(pipeline.result_path(result["key"]).read_text())
    assert saved["request"]["mode"] == "tracked" and saved["track"]["pm_ra"] == pm_ra


def test_tracked_key_depends_on_motion_and_others_do_not():
    a = {"pm_ra": 1.0, "pm_dec": 2.0, "parallax": 0.0, "epoch": 2026.0}
    b = {**a, "pm_ra": 5.0}
    assert pipeline.request_key(RA, DEC, 10, 6, "tracked", a) != pipeline.request_key(RA, DEC, 10, 6, "tracked", b)
    assert pipeline.request_key(RA, DEC, 10, 6, "seasons", a) == pipeline.request_key(RA, DEC, 10, 6, "seasons")


def test_api_needs_a_motion_for_the_tracked_view():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    r = client.get("/api/frames", params={"ra": RA, "dec": DEC, "mode": "tracked"})
    assert r.status_code == 422
    r = client.get("/api/frames", params={"ra": RA, "dec": DEC, "mode": "tracked", "pm_ra": 1e6})
    assert r.status_code == 422


def test_slow_mover_keeps_the_fixed_sky(tmp_path, monkeypatch):
    """Below two pixels between visits the sky is not removed, so the object is not
    subtracted from itself, and the result says so."""
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    n = 60
    exposures = [{"id": f"e{i}", "detector": 6, "mjd": m, "url": "u", "irsa_url": "u", "collection": "test"}
                 for i, m in enumerate([60850.0, 60850.2, 61040.0, 61040.2])]
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [RA, DEC]
    w.wcs.crpix = [n / 2 + 0.5, n / 2 + 0.5]
    w.wcs.cdelt = [-config.PIXEL_ARCSEC / 3600, config.PIXEL_ARCSEC / 3600]
    yy, xx = np.mgrid[:n, :n]

    def fake_cutout(exposure, ra, dec, half):
        x, y = w.world_to_pixel_values(*motion.position_at(RA, DEC, 5000.0, 0.0, 0.0, exposure["mjd"]))
        image = 5 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 2)
        return {"header": w.to_header().tostring(), "box": [0, n, 0, n], "target_xy": [n / 2, n / 2],
                "mjd": exposure["mjd"], "date": "d", "wavelength_um": 4.5, "bandwidth_um": 0.05,
                "image": image.astype("f4"), "flags": np.zeros((n, n), "i4"), "cached": False}

    monkeypatch.setattr(archive, "search", lambda ra, dec: {"exposures": exposures, "errors": []})
    monkeypatch.setattr(archive, "fetch_cutout", fake_cutout)
    images = []
    monkeypatch.setattr(render, "to_png", lambda image, *a: images.append(image) or b"png")
    track = {"pm_ra": 5000.0, "pm_dec": 0.0, "parallax": 0.0, "epoch": 2026.0}
    result = pipeline.build_frames(RA, DEC, 2.0, 6, "tracked", track=track)
    assert not result["track"]["sky_removed"] and not result["stretch"]["signed"]
    assert any("not removed" in w for w in result["warnings"])
    c = images[-1].shape[0] // 2
    assert images[-1][c - 1:c + 2, c - 1:c + 2].max() > 3


def test_name_lookup_returns_the_parallax_for_the_tracked_view():
    from app import resolve

    xml = ("<Sesame><Target><Resolver><jradeg>269.452</jradeg><jdedeg>4.693</jdedeg>"
           "<pm><v>10393.3</v><pmRA>-801.551</pmRA><pmDE>10362.394</pmDE></pm>"
           "<plx><v>546.9759</v><e>0.0401</e><q>A</q></plx></Resolver></Target></Sesame>")
    found = resolve.move_to(resolve.parse_sesame(xml), 2026.0)
    assert found["parallax"] == pytest.approx(546.9759) and found["pm_dec"] == pytest.approx(10362.394)
    assert resolve.parse_sesame("<jradeg>10.6847</jradeg><jdedeg>41.2690</jdedeg>")["parallax"] == 0.0
