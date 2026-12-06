"""Cached frames are re-checked against the archive once they are older than the search cache."""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import archive, config, main, pipeline

RA, DEC, BAND = 10.0, 0.0, 2
OLD = time.time() - (config.SEARCH_TTL_DAYS + 1) * 86400


def exposures(*ids):
    return {"exposures": [{"id": i, "detector": BAND} for i in ids] + [{"id": "other", "detector": 5}], "errors": []}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(main, "_checked", set())

    class Now:  # run the background check at once
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(main.threading, "Thread", Now)
    rebuilt = []
    monkeypatch.setattr(pipeline, "build_frames", lambda *args, **kw: rebuilt.append(args))
    key = pipeline.request_key(RA, DEC, 10.0, BAND, "exposures")
    path = pipeline.result_path(key)
    path.parent.mkdir(parents=True)

    def cached(result, mtime=None):
        path.write_text(json.dumps({"status": "done", "frames": [], **result}))
        if mtime:
            os.utime(path, (mtime, mtime))

    def ask():
        return TestClient(main.app).get("/api/frames", params={"ra": RA, "dec": DEC, "band": BAND}).json()

    return cached, ask, rebuilt, path, monkeypatch


def test_recent_result_is_not_rechecked(setup):
    cached, ask, rebuilt, path, monkeypatch = setup
    monkeypatch.setattr(archive, "search", lambda ra, dec: pytest.fail("searched"))
    cached({"exposure_fingerprint": "x", "checked_at": time.time()})
    assert ask()["status"] == "done" and not rebuilt


def test_new_exposures_trigger_a_rebuild(setup):
    cached, ask, rebuilt, path, monkeypatch = setup
    monkeypatch.setattr(archive, "search", lambda ra, dec: exposures("a", "b", "c"))
    cached({"exposure_fingerprint": pipeline.exposure_fingerprint(exposures("a", "b")["exposures"], BAND),
            "checked_at": OLD})
    assert ask()["status"] == "done"            # the old result is still served meanwhile
    assert rebuilt == [(RA, DEC, 10.0, BAND, "exposures")]
    ask()
    assert len(rebuilt) == 1                    # checked once per server run


def test_unchanged_exposures_only_record_the_check(setup):
    cached, ask, rebuilt, path, monkeypatch = setup
    monkeypatch.setattr(archive, "search", lambda ra, dec: exposures("a", "b"))
    cached({"exposure_fingerprint": pipeline.exposure_fingerprint(exposures("b", "a")["exposures"], BAND),
            "checked_at": OLD})
    ask()
    assert not rebuilt and json.loads(path.read_text())["checked_at"] > OLD + 86400


def test_older_results_are_compared_by_count_and_dated_by_file(setup):
    cached, ask, rebuilt, path, monkeypatch = setup
    monkeypatch.setattr(archive, "search", lambda ra, dec: exposures("a", "b"))
    cached({"exposures_in_band": 2})            # recent file: not checked yet
    ask()
    assert "checked_at" not in json.loads(path.read_text())
    monkeypatch.setattr(main, "_checked", set())
    cached({"exposures_in_band": 2}, mtime=OLD)
    ask()
    saved = json.loads(path.read_text())
    assert not rebuilt and saved["exposure_fingerprint"] and saved["checked_at"] > OLD + 86400


def test_incomplete_search_changes_nothing(setup):
    cached, ask, rebuilt, path, monkeypatch = setup
    monkeypatch.setattr(archive, "search", lambda ra, dec: {**exposures("a"), "errors": ["spherex_qr3: HTTP 502"]})
    cached({"exposure_fingerprint": "old", "checked_at": OLD})
    ask()
    assert not rebuilt and json.loads(path.read_text())["checked_at"] == OLD


def test_frame_address_with_a_version_is_served(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    key = "0123456789abcdef"
    (tmp_path / "frames" / key).mkdir(parents=True)
    (tmp_path / "frames" / key / "000.png").write_bytes(b"png")
    assert TestClient(main.app).get(f"/api/frame/{key}/000.png?v=abc123").content == b"png"
