"""Per-series watch rules: delete N days after watched, keep newest N episodes.

Both are off by default (0). Deleted episodes become Ignored so they are not
downloaded again. Watch state comes from Plex (plex_metadata.sync_section).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import MonitoredSource, Video, VideoStatus


def plan(db: Session, source_id: int | None = None) -> list[dict]:
    q = db.query(MonitoredSource).filter(
        (MonitoredSource.delete_watched_days > 0) | (MonitoredSource.keep_last > 0)
    )
    if source_id is not None:
        q = q.filter(MonitoredSource.id == source_id)
    now = datetime.utcnow()
    items: list[dict] = []
    for source in q.all():
        downloaded = (
            db.query(Video)
            .filter(Video.source_id == source.id, Video.status == VideoStatus.DOWNLOADED.value)
            .all()
        )
        doomed: dict[int, str] = {}
        days = int(source.delete_watched_days or 0)
        if days > 0:
            cutoff = now - timedelta(days=days)
            for v in downloaded:
                if v.watched and v.watched_at and v.watched_at <= cutoff:
                    doomed[v.id] = f"Watched {v.watched_at:%Y-%m-%d}, older than {days} days"
        keep = int(source.keep_last or 0)
        if keep > 0:
            newest = sorted(
                downloaded,
                key=lambda v: (v.published_at or datetime.min, v.id),
                reverse=True,
            )
            for v in newest[keep:]:
                doomed.setdefault(v.id, f"Outside newest {keep} episodes")
        for v in downloaded:
            if v.id in doomed:
                items.append(
                    {
                        "video_db_id": v.id,
                        "source_id": source.id,
                        "source_title": source.title,
                        "youtube_id": v.video_id,
                        "title": v.title,
                        "file_path": v.file_path,
                        "reason": doomed[v.id],
                    }
                )
    return items


def apply(db: Session, *, dry_run: bool = True, source_id: int | None = None) -> dict:
    from . import plex, rename

    items = plan(db, source_id)
    if dry_run:
        return {"dry_run": True, "items": items, "deleted": 0, "errors": []}
    deleted = 0
    errors: list[str] = []
    for item in items:
        video = db.get(Video, item["video_db_id"])
        if not video:
            continue
        path = Path(video.file_path) if video.file_path else None
        try:
            if path and path.exists():
                rename.delete_media_with_sidecars(path)
            video.status = VideoStatus.IGNORED.value
            video.error = f"Deleted by watch rule: {item['reason']}"
            video.file_path = None
            db.add(video)
            deleted += 1
            if path:
                media = video.source.media_type if video.source else "video"
                plex.notify_library_changed(host_file_path=path, media_type=media or "video", removed=True)
        except OSError as exc:
            errors.append(f"{video.video_id}: {exc}")
    db.commit()
    return {"dry_run": False, "items": items, "deleted": deleted, "errors": errors}
