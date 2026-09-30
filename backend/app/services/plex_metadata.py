"""Push ytarr metadata into Plex and pull watch state back.

Personal Media Shows reads almost nothing on its own, so after a scan we match Plex
episodes to ytarr videos by the ``[youtubeId]`` in the file name and set (and lock):
episode title / summary / air date, season titles (playlist names; "Uploads" for the
channel), the show summary (channel About text) and season posters.
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime
from pathlib import Path

from ..config import get_config
from ..db import SessionLocal
from ..models import MonitoredSource, Video, VideoStatus
from . import plex

log = logging.getLogger("ytarr.plex_metadata")

_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{11})\]")
_sync_lock = threading.Lock()
# Seasons / shows already pushed this process: key -> pushed value
_pushed: dict[str, str] = {}


def _show_source(db, source: MonitoredSource) -> MonitoredSource:
    if source.parent_source_id:
        parent = db.get(MonitoredSource, source.parent_source_id)
        if parent:
            return parent
    return source


def _season_title(source: MonitoredSource) -> str:
    if source.parent_source_id and (source.source_type or "").lower() == "playlist":
        return (source.title or "").strip() or f"Season {source.season_number or 2}"
    return "Uploads"


def _match_video(candidates: list[Video], files: list[str]) -> Video | None:
    names = {Path(f.replace("\\", "/")).name.lower() for f in files}
    for v in candidates:
        if v.file_path and Path(v.file_path).name.lower() in names:
            return v
    return None


def sync_section(section_id: str | None = None) -> dict:
    """Match Plex episodes to videos; push metadata and pull watch state."""
    cfg = get_config()
    sid = (section_id or str(cfg.plex_video_section_id or "")).strip()
    if not sid or not getattr(cfg, "plex_enabled", False):
        return {"ok": False, "error": "Plex video library not configured"}
    push = bool(getattr(cfg, "plex_push_metadata", True))
    watch = bool(getattr(cfg, "plex_watch_sync", True))
    if not push and not watch:
        return {"ok": True, "skipped": True}
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "busy": True}
    db = SessionLocal()
    stats = {"matched": 0, "episodes_updated": 0, "seasons_updated": 0, "shows_updated": 0, "watched": 0}
    try:
        episodes = plex.list_episodes(sid)
        ids: set[str] = set()
        for ep in episodes:
            for f in ep["files"]:
                ids.update(_ID_RE.findall(f))
        if not ids:
            return {"ok": True, **stats}
        by_id: dict[str, list[Video]] = {}
        id_list = list(ids)
        for i in range(0, len(id_list), 500):
            for v in (
                db.query(Video)
                .filter(Video.video_id.in_(id_list[i : i + 500]))
                .filter(Video.status == VideoStatus.DOWNLOADED.value)
                .all()
            ):
                by_id.setdefault(v.video_id, []).append(v)

        for ep in episodes:
            found = {m for f in ep["files"] for m in _ID_RE.findall(f)}
            video = None
            for yid in found:
                video = _match_video(by_id.get(yid, []), ep["files"]) or (
                    (by_id.get(yid) or [None])[0]
                )
                if video:
                    break
            if not video:
                continue
            stats["matched"] += 1
            source = video.source
            if video.plex_rating_key != ep["rating_key"]:
                video.plex_rating_key = ep["rating_key"]
            if watch:
                seen = ep["view_count"] > 0
                if seen != bool(video.watched):
                    video.watched = seen
                if seen and ep["last_viewed_at"]:
                    video.watched_at = datetime.utcfromtimestamp(ep["last_viewed_at"])
                elif not seen:
                    video.watched_at = None
                stats["watched"] += int(seen)
            db.add(video)
            if not push or source is None:
                continue

            fields: dict[str, str] = {}
            title = (video.title or "").strip()
            if title and ep["title"] != title:
                fields["title"] = title
            summary = (video.description or "").strip()
            if summary and ep["summary"].strip() != summary:
                fields["summary"] = summary
            if video.published_at:
                day = video.published_at.strftime("%Y-%m-%d")
                if ep["originally_available_at"] != day:
                    fields["originallyAvailableAt"] = day
            if fields and plex.edit_item(sid, ep["rating_key"], 4, fields):
                stats["episodes_updated"] += 1

            season_title = _season_title(source)
            skey = f"season:{ep['season_key']}"
            if ep["season_key"] and _pushed.get(skey) != season_title:
                if plex.edit_item(sid, ep["season_key"], 3, {"title": season_title}):
                    _pushed[skey] = season_title
                    stats["seasons_updated"] += 1
                    poster = Path(source.poster_path) if source.poster_path else None
                    if (
                        source.parent_source_id
                        and poster
                        and poster.is_file()
                        and poster.name.startswith("season")
                    ):
                        plex.upload_poster(ep["season_key"], poster)

            show = _show_source(db, source)
            desc = (show.description or "").strip()
            hkey = f"show:{ep['show_key']}"
            if desc and ep["show_key"] and _pushed.get(hkey) != desc:
                if plex.edit_item(sid, ep["show_key"], 2, {"summary": desc}):
                    _pushed[hkey] = desc
                    stats["shows_updated"] += 1
        db.commit()
        return {"ok": True, **stats}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("Plex metadata sync failed: %s", exc)
        return {"ok": False, "error": str(exc), **stats}
    finally:
        db.close()
        _sync_lock.release()
