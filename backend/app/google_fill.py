"""Google photos for listings that have no picture, fetched by the worker every morning.

A listing Google had nothing for is left alone for RETRY_DAYS, so it does not use up the daily downloads."""
import json
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import google_places
from app.api.google import _has_picture, _query, save_search
from app.config import get_settings
from app.db.models import Event, ItemImage, Place
from app.ingest import media
from app.lifecycle import event_ended

log = logging.getLogger(__name__)

RETRY_DAYS = 30
MAX_FAILURES = 3  # listings in a row, before the run gives up until tomorrow


def _listings(db: Session, now: datetime) -> list[tuple[str, object]]:
    """(kind, item) for what is shown and certain enough to search: venues first, then coming events.
    An unconfirmed pin or a name with no address could bring back another business's photos."""
    places = db.scalars(select(Place).where(Place.review_status == "ok", Place.closed.is_(False))
                        .order_by(Place.created_at.desc())).all()
    certain = {p.id for p in places if p.address_text}
    events = db.scalars(select(Event).where(Event.review_status == "ok", Event.status == "scheduled",
                                            Event.listed.is_(True)).order_by(Event.created_at.desc())).all()
    coming = [e for e in events if e.place_id in certain and not event_ended(
        status=e.status, starts_at=e.starts_at, ends_at=e.ends_at, duration_min=e.duration_min, all_day=e.all_day,
        is_recurring=bool(e.rrule or e.recurrence_text), now=now, rrule=e.rrule)]
    return [("place", p) for p in places if p.id in certain] + [("event", e) for e in coming]


def _saved_for_venue(db: Session, kind: str, item) -> list[tuple[bytes, str, str | None]]:
    """Google photos already on disk for the same venue, so it is not paid for twice."""
    place_id = item.id if kind == "place" else item.place_id
    events = select(Event.id).where(Event.place_id == place_id)
    rows = db.scalars(select(ItemImage).where(ItemImage.kind == "google", ItemImage.path.is_not(None),
                                              (ItemImage.place_id == place_id) | ItemImage.event_id.in_(events))
                      .order_by(ItemImage.rank, ItemImage.id)).all()
    types = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    out: dict[bytes, tuple[bytes, str, str | None]] = {}
    for r in rows:
        f = media.media_root() / r.path
        if f.suffix in types and f.is_file():
            body = f.read_bytes()
            out.setdefault(body, (body, types[f.suffix], r.attribution))
    return list(out.values())[:google_places.MAX_PHOTOS]


def _tried_file():
    return get_settings().data_dir / "google_photo_tried.json"


def _tried(today: date) -> dict[str, str]:
    try:
        data = json.loads(_tried_file().read_text())
    except (OSError, ValueError):
        return {}
    since = (today - timedelta(days=RETRY_DAYS)).isoformat()
    return {k: v for k, v in data.items() if v > since}


def run(db: Session) -> dict:
    s = get_settings()
    if not (google_places.enabled() and s.google_photo_auto and s.google_save_hero):
        return {"skipped": "automatic Google photos are off"}
    now = datetime.now(ZoneInfo(s.default_tz))
    tried = _tried(now.date())
    cap = s.google_photo_auto_daily_cap
    filled = downloads = nothing = failures = 0
    for kind, item in _listings(db, now):
        key = f"{kind}:{item.id}"
        if key in tried or _has_picture(db, kind, item.id):
            continue
        photos = _saved_for_venue(db, kind, item)
        if not photos:
            if google_places.capped(cap):
                continue  # a later event may still reuse its venue's photos
            found = google_places.photos_for(_query(db, kind, item.id))
            if found is None:
                failures += 1
            else:
                for p in found:
                    one = google_places.fetch_photo(p["name"], cap)
                    if one is None:
                        break
                    photos.append((one[0], one[1], p["author"]))
                    downloads += 1
                if not photos and not google_places.capped(cap):
                    tried[key] = now.date().isoformat()
                    if found:
                        failures += 1
                    else:
                        nothing += 1
        if photos:
            save_search(db, kind, item.id, photos, [], first_picture=True)
            filled += 1
            failures = 0
        if failures >= MAX_FAILURES:
            log.warning("google photos: %s failures in a row, stopping until the next run", failures)
            break
    _tried_file().write_text(json.dumps(tried))
    result = {"filled": filled, "downloads": downloads, "no_photos": nothing}
    log.info("google photos: %s", result)
    return result
