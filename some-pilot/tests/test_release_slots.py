from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.config import get_settings
from app.db.models import Job, Publication, VideoVersion
from app.pipeline.approvals import approve_destinations
from app.pipeline.dispatch import enqueue_publication_jobs
from app.pipeline.release_slots import danish_when, next_slot, upcoming

CPH = ZoneInfo("Europe/Copenhagen")
# Tuesday 2 Dec 2026, 09:00 in Copenhagen.
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=CPH).astimezone(timezone.utc)


def local(dt):
    return dt.astimezone(CPH).strftime("%d %H:%M")


def make_video(db, base, fmt):
    video = VideoVersion(script_id=base.script_id, topic_id=base.topic_id, status="AWAITING_OWNER", output_dir=base.output_dir,
                         video_path=base.video_path, thumbnail_path=base.thumbnail_path, post_json={"title": f"{fmt} video", "text": "t"},
                         format=fmt)
    db.add(video)
    db.commit()
    return video


def book(db, video, at, status="QUEUED"):
    db.add(Job(id=f"job-{video.id}-{at.isoformat()}", kind="publish", payload={"video_id": video.id, "platform": "youtube"},
               idempotency_key=f"k-{video.id}-{at.isoformat()}", due_at=at, status=status))
    db.commit()


def test_long_video_goes_to_todays_long_slot(db, awaiting_video):
    long = make_video(db, awaiting_video, "landscape_long")
    assert local(next_slot(db, long, NOW)) == "02 17:00"


def test_one_long_video_per_day(db, awaiting_video):
    first, second = make_video(db, awaiting_video, "landscape_long"), make_video(db, awaiting_video, "landscape_long")
    book(db, first, next_slot(db, first, NOW))
    assert local(next_slot(db, second, NOW)) == "03 17:00"


def test_shorts_two_per_day_and_never_within_three_hours(db, awaiting_video):
    shorts = [make_video(db, awaiting_video, "vertical_explainer") for _ in range(3)]
    times = []
    for video in shorts:
        slot = next_slot(db, video, NOW)
        book(db, video, slot)
        times.append(local(slot))
    assert times == ["02 12:00", "02 20:00", "03 12:00"]


def test_gap_rule_counts_releases_of_any_kind(db, awaiting_video):
    other = make_video(db, awaiting_video, "vertical_explainer")
    book(db, other, datetime(2026, 12, 2, 18, 30, tzinfo=CPH))  # an owner-picked "at" time near the long slot
    long = make_video(db, awaiting_video, "landscape_long")
    assert local(next_slot(db, long, NOW)) == "03 17:00"


def test_recent_publication_blocks_the_slot(db, awaiting_video):
    published = make_video(db, awaiting_video, "landscape_long")
    db.add(Publication(video_version_id=published.id, platform="youtube", account="c", idempotency_key="p1", status="PUBLISHED",
                       published_at=datetime(2026, 12, 2, 8, 0, tzinfo=CPH)))
    db.commit()
    long = make_video(db, awaiting_video, "landscape_long")
    assert local(next_slot(db, long, NOW)) == "03 17:00"


def test_slot_already_passed_today_moves_on(db, awaiting_video):
    long = make_video(db, awaiting_video, "landscape_long")
    late = datetime(2026, 12, 2, 16, 50, tzinfo=CPH).astimezone(timezone.utc)
    assert local(next_slot(db, long, late)) == "03 17:00"


def test_finished_jobs_do_not_block(db, awaiting_video):
    other = make_video(db, awaiting_video, "landscape_long")
    book(db, other, datetime(2026, 12, 2, 17, 0, tzinfo=CPH), status="FAILED")
    long = make_video(db, awaiting_video, "landscape_long")
    assert local(next_slot(db, long, NOW)) == "02 17:00"


def test_slots_follow_settings(db, awaiting_video, monkeypatch):
    monkeypatch.setattr(get_settings(), "release_long_slots", "18:30")
    long = make_video(db, awaiting_video, "landscape_long")
    assert local(next_slot(db, long, NOW)) == "02 18:30"


def test_auto_slot_is_bound_into_the_approval_and_job(db, awaiting_video, monkeypatch):
    monkeypatch.setattr(get_settings(), "dry_run", False)
    monkeypatch.setattr(get_settings(), "publish_enabled", True)
    slot = next_slot(db, awaiting_video, datetime.now(timezone.utc)).isoformat()
    review = approve_destinations(db, awaiting_video, "owner", [{"platform": "youtube", "account": "c", "publish_at": slot}], True)
    assert review.digest_json["destinations"][0]["publish_at"] == slot
    jobs = enqueue_publication_jobs(db, review)
    assert jobs[0].due_at.replace(tzinfo=timezone.utc) == datetime.fromisoformat(slot)
    rows = upcoming(db)
    assert [row["video_id"] for row in rows] == [awaiting_video.id] and rows[0]["platforms"] == ["youtube"]


def test_danish_when():
    assert danish_when(datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc)) == "tor 3. dec kl. 17:00"
