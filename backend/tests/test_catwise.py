"""CatWISE2020 overlay: parsing, units, caching and the fallback to stationary positions. Offline."""

import pytest
import requests


class Answer:
    def __init__(self, text, status=200):
        self.text, self.status = text, status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status}")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "SEED_DIR", tmp_path / "seed")


def test_catwise_sources_are_parsed_in_mas_per_year_and_cached(cache, monkeypatch):
    from app import overlays

    calls = []
    text = ("source_name,ra_pm,dec_pm,pmra,pmdec,w1mpro,w2mpro\n"
            "J085510.74-071442.5 ,133.7949,-7.2451,-8.112,0.677,17.42,13.89\n"
            "J085500.00-071500.0,133.75,-7.25,,,,15.1\n")

    def post(url, data, timeout):
        calls.append(data["QUERY"])
        return Answer(text)

    monkeypatch.setattr(overlays.requests, "post", post)
    first = overlays.catwise_sources(133.7865, -7.2440, 10.0)
    second = overlays.catwise_sources(133.7865, -7.2440, 10.0)
    assert len(calls) == 1 and first == second                     # second call comes from the cache
    assert "FROM catwise_2020" in calls[0] and "ra_pm, dec_pm" in calls[0]
    assert "CIRCLE('ICRS', 133.786500, -7.244000, 0.16500)" in calls[0]
    assert "w2mpro < 16.5 ORDER BY w2mpro" in calls[0]
    dwarf, plain = first["sources"]
    assert dwarf["id"] == "J085510.74-071442.5"
    assert (dwarf["pmra"], dwarf["pmdec"]) == (-8112.0, 677.0)     # arcsec/yr -> mas/yr
    assert dwarf["w1"] - dwarf["w2"] == pytest.approx(3.53)
    assert (plain["pmra"], plain["pmdec"], plain["w1"]) == (0.0, 0.0, None)
    assert first["epoch_mjd"] == 57170.0 and first["positions"] == "motion fit"


def test_catwise_falls_back_to_stationary_positions_when_the_query_is_rejected(cache, monkeypatch):
    from app import overlays

    calls = []

    def post(url, data, timeout):
        calls.append(data["QUERY"])
        if "ra_pm" in data["QUERY"]:
            return Answer("bad column", status=400)
        return Answer("source_name,ra,dec,pmra,pmdec,w1mpro,w2mpro\nJ1,10.0,20.0,0.1,-0.2,12.0,11.9\n")

    monkeypatch.setattr(overlays.requests, "post", post)
    result = overlays.catwise_sources(10.0, 20.0, 10.0)
    assert len(calls) == 2                                          # no retry of a rejected query
    assert result["positions"] == "stationary fit"
    assert result["sources"][0]["pmra"] == 100.0


def test_catwise_unreachable_gives_503(cache, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main, overlays

    def post(url, data, timeout):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(overlays.requests, "post", post)
    monkeypatch.setattr(overlays.time, "sleep", lambda s: None)
    client = TestClient(main.app)
    response = client.get("/api/catwise", params={"ra": 10, "dec": 20, "fov": 10})
    assert response.status_code == 503
    assert "CatWISE" in response.json()["detail"]
    assert client.get("/api/catwise", params={"ra": 400, "dec": 20}).status_code == 422
