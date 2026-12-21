import json
import uuid
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from app import google_fill, google_places
from app.config import get_settings


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    s = get_settings()
    for name, value in (("google_places_key", "k"), ("data_dir", tmp_path), ("google_photo_daily_cap", 5),
                        ("google_photo_monthly_cap", 8), ("google_photo_auto_daily_cap", 3),
                        ("google_photo_auto", True), ("google_save_hero", True)):
        monkeypatch.setattr(s, name, value)
    monkeypatch.setattr(google_places, "_today", lambda: date(2026, 3, 10))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, content=b"img", headers={"content-type": "image/jpeg"}, request=httpx.Request("GET", url)))


def _fetch(n, cap=None):
    return sum(google_places.fetch_photo("places/p/photos/a", cap) is not None for _ in range(n))


def test_the_monthly_cap_holds_across_days(monkeypatch):
    assert _fetch(10) == 5
    monkeypatch.setattr(google_places, "_today", lambda: date(2026, 3, 11))
    assert _fetch(10) == 3 and google_places.capped()
    monkeypatch.setattr(google_places, "_today", lambda: date(2026, 4, 1))
    assert _fetch(10) == 5


def test_a_lower_cap_leaves_the_rest_of_the_day():
    assert _fetch(10, cap=3) == 3
    assert _fetch(10) == 2


def test_a_failed_download_still_counts(monkeypatch):
    def boom(url, **kw):
        raise httpx.ConnectError("x")

    monkeypatch.setattr(httpx, "get", boom)
    assert _fetch(1) == 0 and google_places.usage() == (1, 1)


def test_an_unreadable_counter_downloads_nothing(tmp_path):
    (tmp_path / "google_photo_usage.json").write_text("{broken")
    assert google_places.capped() and _fetch(1) == 0


def test_the_old_counter_keeps_todays_downloads(tmp_path):
    (tmp_path / "google_photo_usage.json").write_text(json.dumps({"date": "2026-03-11", "count": 4}))  # UTC date
    assert google_places.usage() == (4, 4)


def _run(monkeypatch, n, found):
    items = [("place", SimpleNamespace(id=uuid.uuid4())) for _ in range(n)]
    saved = []
    monkeypatch.setattr(google_fill, "_listings", lambda db, now: items)
    monkeypatch.setattr(google_fill, "_has_picture", lambda db, kind, i: False)
    monkeypatch.setattr(google_fill, "_saved_for_venue", lambda db, kind, item: [])
    monkeypatch.setattr(google_fill, "_query", lambda db, kind, i: "q")
    monkeypatch.setattr(google_fill, "save_search", lambda db, kind, i, photos, *a, **kw: saved.append(len(photos)))
    monkeypatch.setattr(google_places, "photos_for", lambda q: found)
    return google_fill.run(None), saved


def test_the_run_stops_at_its_own_daily_cap(monkeypatch):
    result, saved = _run(monkeypatch, 4, [{"name": "a", "author": None}, {"name": "b", "author": None}])
    assert result == {"filled": 2, "downloads": 3, "no_photos": 0} and saved == [2, 1]


def test_a_listing_with_no_photos_is_left_alone(monkeypatch, tmp_path):
    result, _ = _run(monkeypatch, 2, [])
    assert result["no_photos"] == 2
    assert len(json.loads((tmp_path / "google_photo_tried.json").read_text())) == 2


def test_a_google_outage_marks_nothing_as_tried(monkeypatch, tmp_path):
    result, _ = _run(monkeypatch, 5, None)
    assert result["filled"] == 0
    assert json.loads((tmp_path / "google_photo_tried.json").read_text()) == {}
