"""Photos of a place from Google Places (New). Off until GOOGLE_PLACES_KEY is set.

Built to stay inside Google's free tiers, and its rules:
- Text Search asks for place ids only and Place Details for photos only: both are free, unlimited requests.
- Only downloading an image is billed ($7 per 1,000 after 1,000 free a month), so those are counted and stopped at
  a daily and a monthly cap (GOOGLE_PHOTO_DAILY_CAP, GOOGLE_PHOTO_MONTHLY_CAP), counted in DATA_DIR so a restart
  does not reset them.
- Place ids may be remembered, photo names may not (Google's terms): each image looks its name up fresh."""
import json
import logging
import os
import threading
from contextlib import contextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings

try:
    import fcntl
except ImportError:  # Windows, for development
    fcntl = None

log = logging.getLogger(__name__)

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
DETAILS_URL = "https://places.googleapis.com/v1/places/{id}"
MEDIA_URL = "https://places.googleapis.com/v1/{name}/media"
MAX_PHOTOS = 5
PHOTO_WIDTH = 1200
TIMEOUT = 10

_place_ids: dict[str, str] = {}
_thread_lock = threading.Lock()


def enabled() -> bool:
    return bool(get_settings().google_places_key)


def _usage_file():
    return get_settings().data_dir / "google_photo_usage.json"


def _today() -> date:
    """Google's quotas turn over at midnight Pacific."""
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


@contextmanager
def _locked():
    """The api and the worker share the counter, so reading and adding to it is one step."""
    path = _usage_file().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _thread_lock, path.open("a") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)  # released when the file closes
        yield


def _saved_this_month(today: date) -> int:
    """Google pictures on disk from this month, to start the monthly count of a counter that had none."""
    folder = get_settings().data_dir / "media" / "item-images"
    start = datetime(today.year, today.month, 1, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()
    return sum(1 for f in folder.glob("google-*") if f.stat().st_mtime >= start)


def usage() -> tuple[int, int]:
    """(downloads today, downloads this month). Raises if the counter is there but cannot be read."""
    today = _today()
    try:
        data = json.loads(_usage_file().read_text())
    except FileNotFoundError:
        return 0, _saved_this_month(today)
    day, count = str(data["date"]), int(data["count"])
    if "month" not in data:  # written before the monthly count, with the server's UTC date
        used = count if day >= today.isoformat() else 0
        return used, max(used, _saved_this_month(today))
    used = count if day == today.isoformat() else 0
    return used, int(data["month_count"]) if data["month"] == today.isoformat()[:7] else 0


def _room(daily_cap: int | None = None) -> bool:
    s = get_settings()
    day, month = usage()
    cap = s.google_photo_daily_cap if daily_cap is None else min(daily_cap, s.google_photo_daily_cap)
    return day < cap and month < s.google_photo_monthly_cap


def capped(daily_cap: int | None = None) -> bool:
    """No download is left today or this month (also when the counter cannot be read)."""
    try:
        return not _room(daily_cap)
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("could not read google photo usage, not downloading: %s", e)
        return True


def _reserve(daily_cap: int | None = None) -> bool:
    """Count one download before it is made, so no failure or second process can go over a cap."""
    try:
        with _locked():
            if not _room(daily_cap):
                return False
            day, month = usage()
            today = _today().isoformat()
            tmp = _usage_file().with_suffix(".tmp")
            tmp.write_text(json.dumps({"date": today, "count": day + 1, "month": today[:7], "month_count": month + 1}))
            os.replace(tmp, _usage_file())
            return True
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("could not record google photo usage, not downloading: %s", e)
        return False


def _headers(mask: str | None = None) -> dict:
    h = {"X-Goog-Api-Key": get_settings().google_places_key}
    if mask:
        h["X-Goog-FieldMask"] = mask
    return h


class LookupFailed(Exception):
    """Google could not be asked."""


def place_id(query: str) -> str | None:
    """Google's id for the best match of `query` (free request, the id may be remembered)."""
    if query in _place_ids:
        return _place_ids[query]
    try:
        r = httpx.post(SEARCH_URL, headers=_headers("places.id"), json={"textQuery": query, "maxResultCount": 1},
                       timeout=TIMEOUT)
        r.raise_for_status()
        places = r.json().get("places") or []
    except (httpx.HTTPError, ValueError) as e:
        log.warning("google place search failed: %s", e)
        raise LookupFailed from e
    if not places or not places[0].get("id"):
        return None
    _place_ids[query] = places[0]["id"]
    return _place_ids[query]


def photos_for(query: str) -> list[dict] | None:
    """[{name, author}] fresh from Google, at most MAX_PHOTOS; None if Google could not be asked.
    Free; nothing is kept."""
    if not enabled() or not query.strip() or capped():
        return []
    try:
        pid = place_id(query)
    except LookupFailed:
        return None
    if not pid:
        return []
    try:
        r = httpx.get(DETAILS_URL.format(id=pid), headers=_headers("photos"), timeout=TIMEOUT)
        r.raise_for_status()
        photos = r.json().get("photos") or []
    except (httpx.HTTPError, ValueError) as e:
        log.warning("google place photos failed: %s", e)
        return None
    return [{"name": p["name"], "author": ((p.get("authorAttributions") or [{}])[0].get("displayName"))}
            for p in photos[:MAX_PHOTOS] if p.get("name")]


def fetch_photo(name: str, daily_cap: int | None = None) -> tuple[bytes, str] | None:
    """The image itself: the one billed request, so it is counted against the caps first.
    `daily_cap` lowers today's limit for this call."""
    if not _reserve(daily_cap):
        return None
    try:
        r = httpx.get(MEDIA_URL.format(name=name), params={"maxWidthPx": PHOTO_WIDTH}, headers=_headers(),
                      timeout=TIMEOUT, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("google photo failed: %s", e)
        return None
    return r.content, r.headers.get("content-type", "image/jpeg")
