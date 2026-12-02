"""Release spacing: pick the next free publication time so approved videos go out one at a time.

Why: the 28 Nov batch (21 uploads in 39 minutes) left the last 8 Shorts with no Shorts-feed traffic at all
(data/analytics/performance-2026-12-02.md). Rules, in the channel's local time zone:
  - at most one long video per calendar day, at the long slot (17:00 by default);
  - at most two Shorts per calendar day, at the Short slots (12:00 and 20:00 by default);
  - any two releases at least MIN_GAP apart.
A release is every queued/running publish job (all destinations of one video share one time) plus every publication
that already went out. The chosen time becomes the destinations' publish_at, so it is bound into the owner's approval.
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Job, Publication, VideoVersion

MIN_GAP = timedelta(hours=3)
MIN_LEAD = timedelta(minutes=15)
LOOKAHEAD_DAYS = 90
LONG_PER_DAY = 1
SHORTS_PER_DAY = 2
SHORT_FORMATS = {"vertical_explainer"}


def _slots(value: str) -> list[time]:
    return sorted(time.fromisoformat(part.strip()) for part in value.split(",") if part.strip())


def kind_of(video: VideoVersion) -> str:
    vertical = video.format in SHORT_FORMATS or (video.features_json or {}).get("aspect_ratio") == "9:16"
    return "short" if vertical else "long"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def booked_releases(db: Session, since: datetime, exclude_video_id: int | None = None) -> list[dict]:
    """One entry per video already released or queued to release after `since` (UTC): {video_id, at, kind}."""
    at_by_video: dict[int, datetime] = {}
    for job in db.query(Job).filter(Job.kind == "publish", Job.status.in_(("QUEUED", "RUNNING"))).all():
        video_id = (job.payload or {}).get("video_id")
        if video_id is not None:
            at = _utc(job.due_at)
            at_by_video[video_id] = min(at, at_by_video.get(video_id, at))
    for publication in db.query(Publication).filter(Publication.published_at.isnot(None)).all():
        at = _utc(publication.published_at)
        at_by_video[publication.video_version_id] = min(at, at_by_video.get(publication.video_version_id, at))
    videos = {video.id: video for video in db.query(VideoVersion).filter(VideoVersion.id.in_(list(at_by_video))).all()} if at_by_video else {}
    return sorted(
        ({"video_id": video_id, "at": at, "kind": kind_of(videos[video_id]) if video_id in videos else "long"}
         for video_id, at in at_by_video.items() if at >= since and video_id != exclude_video_id),
        key=lambda item: item["at"],
    )


def next_slot(db: Session, video: VideoVersion, now: datetime | None = None) -> datetime:
    """The earliest free release time (UTC) for this video under the spacing rules."""
    settings = get_settings()
    zone = ZoneInfo(settings.app_timezone)
    now = _utc(now or datetime.now(timezone.utc))
    kind = kind_of(video)
    slots = _slots(settings.release_short_slots if kind == "short" else settings.release_long_slots)
    per_day = SHORTS_PER_DAY if kind == "short" else LONG_PER_DAY
    booked = booked_releases(db, now - timedelta(days=2), exclude_video_id=video.id)
    same_kind_per_day: dict[date, int] = {}
    for item in booked:
        if item["kind"] == kind:
            day = item["at"].astimezone(zone).date()
            same_kind_per_day[day] = same_kind_per_day.get(day, 0) + 1
    start = now.astimezone(zone).date()
    for offset in range(LOOKAHEAD_DAYS):
        day = start + timedelta(days=offset)
        if same_kind_per_day.get(day, 0) >= per_day:
            continue
        for slot in slots:
            candidate = datetime.combine(day, slot, tzinfo=zone).astimezone(timezone.utc)
            if candidate < now + MIN_LEAD:
                continue
            if any(abs(candidate - item["at"]) < MIN_GAP for item in booked):
                continue
            return candidate
    raise ValueError("no_free_release_slot")


def upcoming(db: Session, now: datetime | None = None) -> list[dict]:
    """Queued releases for the plan page, soonest first, with local time, title and platforms."""
    zone = ZoneInfo(get_settings().app_timezone)
    now = _utc(now or datetime.now(timezone.utc))
    grouped: dict[int, dict] = {}
    for job in db.query(Job).filter(Job.kind == "publish", Job.status.in_(("QUEUED", "RUNNING"))).all():
        payload = job.payload or {}
        video_id = payload.get("video_id")
        if video_id is None:
            continue
        entry = grouped.setdefault(video_id, {"video_id": video_id, "at": _utc(job.due_at), "platforms": [], "status": job.status})
        entry["at"] = min(entry["at"], _utc(job.due_at))
        entry["platforms"].append(payload.get("platform", "?"))
        if job.status == "RUNNING":
            entry["status"] = "RUNNING"
    videos = {video.id: video for video in db.query(VideoVersion).filter(VideoVersion.id.in_(list(grouped))).all()} if grouped else {}
    rows = []
    for video_id, entry in grouped.items():
        video = videos.get(video_id)
        local = entry["at"].astimezone(zone)
        rows.append({
            **entry,
            "platforms": sorted(entry["platforms"]),
            "local": local,
            "due": entry["at"] <= now,
            "kind": kind_of(video) if video else "long",
            "title": ((video.post_json or {}).get("title") or (video.post_json or {}).get("text", "")[:80]) if video else f"video {video_id}",
        })
    return sorted(rows, key=lambda row: row["at"])


DANISH_DAYS = ["man", "tir", "ons", "tor", "fre", "lør", "søn"]
DANISH_MONTHS = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]


def danish_when(value: datetime) -> str:
    local = _utc(value).astimezone(ZoneInfo(get_settings().app_timezone))
    return f"{DANISH_DAYS[local.weekday()]} {local.day}. {DANISH_MONTHS[local.month - 1]} kl. {local:%H:%M}"
