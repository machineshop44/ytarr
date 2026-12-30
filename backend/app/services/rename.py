"""Rename/organize downloaded files to Plex-friendly layouts.

Video (TV Shows library + Personal Media Shows + Local Media Assets):
  LibraryRoot/
    Channel Name/
      poster.jpg
      season02-poster.jpg
      Season 01/
        Channel Name - S01E01 - Episode Title [youtubeId].mkv
        Channel Name - S01E01 - Episode Title [youtubeId].jpg      (episode thumb)
        Channel Name - S01E01 - Episode Title [youtubeId].en.srt   (subtitles)
  Date naming mode: Channel Name - 2024-03-15 - Episode Title [youtubeId].mkv

Music (Plex Music artist folders + embedded MusicBrainz tags):
  MusicRoot/
    Artist Name/[Album/]Track Title.m4a

Never invent 0000-00-00. Episode numbers are assigned once (see monitor.refresh_episode_numbers).
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session, joinedload, object_session

from ..config import get_config
from ..models import MonitoredSource, Video, VideoStatus
from . import activity


_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

MEDIA_EXTS = frozenset(
    {".mkv", ".mp4", ".m4v", ".webm", ".mov", ".avi", ".m4a", ".mp3", ".opus", ".ogg", ".flac", ".wav"}
)
# Files named "<media stem>.<something>" that travel with the media file
_SIDECAR_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".srt", ".vtt", ".ass", ".nfo", ".info.json")


# yt-dlp intermediate names: "Title [id].f401.mp4", ".temp.mkv", ".part.mp4"
_INCOMPLETE_STEM = re.compile(r"\.(?:f\d+|temp|part)$", re.IGNORECASE)


def is_media_file(path: Path) -> bool:
    return path.suffix.lower() in MEDIA_EXTS


def is_complete_media_file(path: Path) -> bool:
    """Finished media, not a merge fragment or partial."""
    return is_media_file(path) and not _INCOMPLETE_STEM.search(path.stem)


def sidecars_for(media: Path) -> list[Path]:
    """Thumbnails / subtitles / NFO / info.json that share the media file's basename."""
    prefix = media.stem + "."
    out: list[Path] = []
    try:
        for p in media.parent.iterdir():
            if p == media or not p.is_file() or is_media_file(p):
                continue
            name = p.name
            if name.startswith(prefix) and name.lower().endswith(_SIDECAR_EXTS):
                out.append(p)
    except OSError:
        pass
    return out


def delete_media_with_sidecars(media: Path) -> list[str]:
    removed: list[str] = []
    for p in [*sidecars_for(media), media]:
        try:
            if p.exists():
                p.unlink()
                removed.append(str(p))
        except OSError:
            pass
    return removed


_DATE_IN_NAME = re.compile(r"(?<!\d)(20\d{2}|19\d{2})[-_.](\d{2})[-_.](\d{2})(?!\d)")
_COMPACT_DATE = re.compile(r"(?<!\d)((?:20|19)\d{2})(\d{2})(\d{2})(?!\d)")


@dataclass
class RenamePlan:
    video_db_id: int
    youtube_id: str
    title: str
    source_title: str
    current_path: str | None
    new_path: str
    needs_rename: bool
    reason: str | None = None


def _safe_name(text: str, max_len: int = 180) -> str:
    cleaned = _ILLEGAL.sub("", text).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:max_len] or "Untitled").rstrip(" .")


def _date_from_filename(name: str) -> str | None:
    m = _DATE_IN_NAME.search(name)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = _COMPACT_DATE.search(name)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def _date_prefix(video: Video, current: Path | None = None) -> str | None:
    """Return YYYY-MM-DD or None — never fabricate 0000-00-00."""
    if video.published_at:
        return video.published_at.strftime("%Y-%m-%d")
    if current:
        parsed = _date_from_filename(current.name)
        if parsed:
            return parsed
        try:
            ts = current.stat().st_mtime
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        except OSError:
            pass
    return None


def _is_audio(source: MonitoredSource | None) -> bool:
    return bool(source) and (source.media_type or "video").strip().lower() == "audio"


def retarget_show_folder(db: Session, source: MonitoredSource, folder_name: str) -> dict:
    """Change the on-disk series folder (Sonarr path) and queue filename updates.

    Nested playlists live in the parent channel folder, so only the channel
    (or a standalone series) can be moved.
    """
    if getattr(source, "parent_source_id", None):
        raise ValueError("This season is stored in the channel folder. Rename the channel instead.")
    new = _safe_name(folder_name)
    if not new or new == "Untitled":
        raise ValueError("Folder name is empty after removing characters Windows cannot use.")
    old = show_folder_name(source)
    if new == old:
        source.folder_name = new
        db.add(source)
        db.commit()
        return {"changed": False, "folder_name": new, "source_ids": []}

    root = _library_root_for(source)
    old_dir = root / old
    new_dir = root / new
    if (
        old_dir.exists()
        and new_dir.exists()
        and old_dir.resolve() != new_dir.resolve()
    ):
        raise ValueError(f"A folder named {new} already exists in the library.")

    source.folder_name = new
    db.add(source)
    db.commit()

    if old_dir.exists() and old_dir.resolve() != new_dir.resolve():
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(old_dir), str(new_dir))
        except OSError as exc:
            source.folder_name = old
            db.add(source)
            db.commit()
            raise ValueError(f"Could not move the folder: {exc}") from exc

        def _swap(path: str) -> str:
            text = str(Path(path))
            old_s = str(old_dir)
            if text.lower().startswith(old_s.lower()):
                return str(new_dir) + text[len(old_s) :]
            return path

        child_ids = [
            row.id
            for row in db.query(MonitoredSource.id)
            .filter(MonitoredSource.parent_source_id == source.id)
            .all()
        ]
        owner_ids = [source.id, *child_ids]
        for row in db.query(MonitoredSource).filter(MonitoredSource.id.in_(owner_ids)).all():
            for attr in ("poster_path", "fanart_path"):
                current = getattr(row, attr, None)
                if current:
                    setattr(row, attr, _swap(str(current)))
            db.add(row)
        for video in db.query(Video).filter(Video.source_id.in_(owner_ids)).all():
            if video.file_path:
                video.file_path = _swap(video.file_path)
                db.add(video)
        db.commit()
        return {"changed": True, "folder_name": new, "source_ids": owner_ids}

    return {"changed": True, "folder_name": new, "source_ids": [source.id]}


def show_folder_name(source: MonitoredSource) -> str:
    """Channel folder for nested playlists; otherwise this source's folder."""
    parent_id = getattr(source, "parent_source_id", None)
    if parent_id:
        sess = object_session(source)
        parent = sess.get(MonitoredSource, parent_id) if sess else None
        if parent:
            return _safe_name(parent.folder_name or parent.title or "Unknown")
    return _safe_name(source.folder_name or source.title or "Unknown")


def season_number_for(source: MonitoredSource) -> int:
    n = int(getattr(source, "season_number", None) or 1)
    return max(1, min(n, 999))


def _episode_int(video: Video) -> int:
    try:
        return int(getattr(video, "episode_number", None) or 0)
    except (TypeError, ValueError):
        return 0


def episode_number_for(video: Video) -> int:
    """Assigned episode number; assigns the next free number when missing."""
    ep = _episode_int(video)
    if ep <= 0:
        sess = object_session(video)
        source = getattr(video, "source", None)
        if sess is not None and source is not None:
            from . import monitor

            monitor.refresh_episode_numbers(sess, source)
            ep = _episode_int(video)
    return max(0, min(ep, 9999))


def music_album_name(source: MonitoredSource) -> str:
    """Album for Plex Music: playlist title for playlist sources, else Singles."""
    if (source.source_type or "").lower() == "playlist" and (source.title or "").strip():
        return _safe_name(source.title)
    return "Singles"


def _music_artist_folder(
    source: MonitoredSource,
    video: Video,
    current: Path | None = None,
) -> str:
    """Plex Music artist folder — never use the track title as the artist."""
    track = _safe_name(video.title or "", 200)
    candidates: list[str] = []

    folder = (source.folder_name or "").strip()
    if folder:
        candidates.append(folder)
    if source.source_type == "channel" and (source.title or "").strip():
        candidates.append(source.title.strip())
    if current and current.parent.is_dir():
        parent = current.parent.name.strip()
        root_names = {
            Path(get_config().music_library_root).name.lower(),
            Path(get_config().library_root).name.lower(),
            "music",
            "library",
        }
        if parent and parent.lower() not in root_names:
            candidates.append(parent)

    for raw in candidates:
        safe = _safe_name(raw)
        if not safe:
            continue
        # Reject when folder was wrongly set to the song title (single-track adds)
        if track and safe.lower() == track.lower():
            continue
        return safe
    return "Unknown Artist"


def music_artist_folder(
    source: MonitoredSource,
    video: Video,
    current: Path | None = None,
) -> str:
    """Public helper: Plex Music artist folder name for a track."""
    return _music_artist_folder(source, video, current)


def desired_relative_path(
    source: MonitoredSource,
    video: Video,
    ext: str,
    *,
    current: Path | None = None,
) -> Path:
    ext = ext.lstrip(".") or "mp4"
    title = _safe_name(video.title, 200)

    if _is_audio(source):
        # Plex Music: Artist / [Album /] Title.ext — no YouTube [id] (Plex uses tags / MB)
        artist = _music_artist_folder(source, video, current)
        folder = Path(artist)
        if getattr(get_config(), "music_album_folders", False):
            folder = folder / music_album_name(source)
        filename = f"{title}.{ext}"
        target = folder / filename
        # Disambiguate collisions without agent-style [brackets]
        if current is not None:
            try:
                library_root = _library_root_for(source)
                full = library_root / target
                if full.exists() and full.resolve() != current.resolve():
                    filename = f"{title} ({video.video_id}).{ext}"
                    target = folder / filename
            except OSError:
                pass
        return target

    show = show_folder_name(source)
    season = season_number_for(source)
    season_dir = f"Season {season:02d}"
    if (getattr(source, "naming_mode", "") or "episode") == "date":
        day = _date_prefix(video, current)
        if day:
            # Plex date-based episodes: "Show - YYYY-MM-DD - Title"
            return Path(show) / season_dir / f"{show} - {day} - {title} [{video.video_id}].{ext}"
    episode = episode_number_for(video)
    filename = f"{show} - S{season:02d}E{episode:02d} - {title} [{video.video_id}].{ext}"
    return Path(show) / season_dir / filename


def _library_root_for(source: MonitoredSource | None) -> Path:
    cfg = get_config()
    if _is_audio(source):
        return Path(cfg.music_library_root)
    return Path(cfg.library_root)


def _find_file_by_id(root: Path, video_id: str) -> Path | None:
    if not root.exists():
        return None
    needles = (f"[{video_id}]", f"({video_id})")
    for path in root.rglob("*"):
        if not path.is_file() or not is_media_file(path):
            continue
        if any(n in path.name for n in needles):
            return path
    return None


def _resolve_current(
    library_root: Path,
    video: Video,
    source: MonitoredSource | None = None,
) -> Path | None:
    if video.file_path:
        p = Path(video.file_path)
        if p.exists():
            return p
    scoped = library_root
    if source:
        try:
            show = show_folder_name(source)
            candidate = library_root / show
            if candidate.is_dir():
                scoped = candidate
        except Exception:
            pass
    return _find_file_by_id(scoped, video.video_id)


def apply_path_mapping(path: str) -> str:
    """Translate a host library path to the Plex-visible path when mappings exist."""
    from . import plex

    return plex.map_host_path_to_plex(path) if path else path


def _write_nfo_for(video: Video, source: MonitoredSource | None, media: Path) -> None:
    """Jellyfin/Kodi NFOs (opt-in). Plex ignores NFO files entirely."""
    if _is_audio(source) or not media.exists():
        return
    if not getattr(get_config(), "write_nfo", False):
        # Older builds wrote movie-style NFOs next to every episode — clean them up
        try:
            media.with_suffix(".nfo").unlink(missing_ok=True)
        except OSError:
            pass
        return
    try:
        from . import nfo, ytdlp

        desc = (getattr(video, "description", None) or "").strip()
        if not desc:
            desc = ytdlp.fetch_video_description(video.video_id) or ""
            if desc:
                video.description = desc
        nfo.write_episode_nfo(media, video, source, description=desc or None)
        if source is not None:
            show_dir = media.parent.parent if media.parent.name.lower().startswith("season ") else media.parent
            nfo.write_tvshow_nfo(show_dir, _show_source(source))
    except Exception:
        pass


def _show_source(source: MonitoredSource) -> MonitoredSource:
    parent_id = getattr(source, "parent_source_id", None)
    if parent_id:
        sess = object_session(source)
        parent = sess.get(MonitoredSource, parent_id) if sess else None
        if parent:
            return parent
    return source


def _set_mtime(video: Video, media: Path) -> None:
    if not video.published_at or not getattr(get_config(), "set_file_mtime", True):
        return
    try:
        ts = video.published_at.timestamp()
        for p in [media, *sidecars_for(media)]:
            os.utime(p, (ts, ts))
    except (OSError, OverflowError, ValueError):
        pass


def clone_for_twin(src: Path, video_id: str) -> Path:
    """Temp copy (or same-drive hardlink) of a twin's media + sidecars for organize()."""
    tmp = src.parent / f".ytarr-twin-{video_id}{src.suffix}"
    if tmp.exists():
        tmp.unlink()
    linked = False
    if getattr(get_config(), "hardlink_twins", True):
        try:
            os.link(src, tmp)
            linked = True
        except OSError:
            linked = False
    if not linked:
        shutil.copy2(src, tmp)
    for side in sidecars_for(src):
        dest = tmp.parent / (tmp.stem + side.name[len(src.stem) :])
        try:
            shutil.copy2(side, dest)
        except OSError:
            pass
    return tmp


def _move_with_sidecars(current: Path, target: Path) -> None:
    sidecars = sidecars_for(current)
    shutil.move(str(current), str(target))
    for side in sidecars:
        dest = target.parent / (target.stem + side.name[len(current.stem) :])
        try:
            if dest.exists():
                dest.unlink()
            shutil.move(str(side), str(dest))
        except OSError:
            pass


def _remove_superseded(video: Video, keep: Path, target: Path) -> None:
    """Delete older copies of this video (any extension) — quality upgrades / re-grabs."""
    needle = f"[{video.video_id}]"
    stale: set[Path] = set()
    try:
        if target.parent.is_dir():
            for p in target.parent.iterdir():
                if p.is_file() and is_media_file(p) and needle in p.name:
                    stale.add(p)
    except OSError:
        pass
    if video.file_path:
        old = Path(video.file_path)
        if old.is_file():
            stale.add(old)
    for p in stale:
        try:
            if p.resolve() == keep.resolve():
                continue
        except OSError:
            continue
        delete_media_with_sidecars(p)


def organize_downloaded_file(
    db: Session,
    video: Video,
    source: MonitoredSource | None,
    current: Path,
) -> Path:
    """Move a freshly downloaded file into the Plex layout. Updates video.file_path."""
    if not source or not current.exists():
        return current
    library_root = _library_root_for(source)
    rel = desired_relative_path(source, video, current.suffix, current=current)
    target = library_root / rel
    try:
        if current.resolve() == target.resolve():
            _remove_superseded(video, current, target)
            video.file_path = str(current)
            # Heal music folder_name if it was the track title
            if _is_audio(source):
                artist = _music_artist_folder(source, video, current)
                if (source.folder_name or "").strip().lower() != artist.lower():
                    source.folder_name = artist
                    db.add(source)
            db.add(video)
            _write_nfo_for(video, source, current)
            _set_mtime(video, current)
            return current

        target.parent.mkdir(parents=True, exist_ok=True)
        # Prefer the newly downloaded file (quality upgrade / re-grab): drop older copies
        # of this video in the target folder regardless of extension, plus its sidecars.
        _remove_superseded(video, current, target)
        if target.exists() and target.resolve() != current.resolve():
            delete_media_with_sidecars(target)

        _move_with_sidecars(current, target)
        video.file_path = str(target)
        db.add(video)

        if _is_audio(source):
            artist = target.parent.name
            if getattr(get_config(), "music_album_folders", False):
                artist = target.parent.parent.name
            if artist and (source.folder_name or "").strip().lower() != artist.lower():
                source.folder_name = artist
                db.add(source)

        try:
            parent = current.parent
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
        _write_nfo_for(video, source, target)
        _set_mtime(video, target)
        return target
    except OSError:
        video.file_path = str(current)
        db.add(video)
        return current


def preview_renames(db: Session, source_id: int | None = None) -> list[RenamePlan]:
    from . import monitor as monitor_svc

    q = (
        db.query(Video)
        .options(joinedload(Video.source))
        .join(MonitoredSource)
        .filter(Video.status == VideoStatus.DOWNLOADED.value)
    )
    if source_id is not None:
        q = q.filter(Video.source_id == source_id)
    videos = q.order_by(MonitoredSource.title.asc(), Video.published_at.asc()).all()

    seen_sources: set[int] = set()
    for video in videos:
        source = video.source
        if source and source.id not in seen_sources:
            monitor_svc.ensure_source_season(db, source)
            monitor_svc.refresh_episode_numbers(db, source)
            seen_sources.add(source.id)

    plans: list[RenamePlan] = []
    for video in videos:
        source = video.source
        library_root = _library_root_for(source)
        current = _resolve_current(library_root, video, source)
        if not current:
            cfg = get_config()
            alt = Path(cfg.library_root)
            if alt != library_root:
                current = _resolve_current(alt, video, source)
            if not current:
                alt = Path(cfg.music_library_root)
                if alt != library_root:
                    current = _resolve_current(alt, video, source)
        if not current:
            plans.append(
                RenamePlan(
                    video_db_id=video.id,
                    youtube_id=video.video_id,
                    title=video.title,
                    source_title=source.title if source else "?",
                    current_path=video.file_path,
                    new_path="",
                    needs_rename=False,
                    reason="File not found on disk",
                )
            )
            continue

        rel = desired_relative_path(source, video, current.suffix, current=current)
        target = library_root / rel
        needs = current.resolve() != target.resolve()
        plans.append(
            RenamePlan(
                video_db_id=video.id,
                youtube_id=video.video_id,
                title=video.title,
                source_title=source.title if source else "?",
                current_path=str(current),
                new_path=str(target),
                needs_rename=needs,
                reason=None if needs else "Already correct",
            )
        )
    return plans


@activity.tracked("Renaming files")
def apply_renames(
    db: Session,
    *,
    source_id: int | None = None,
    video_ids: list[int] | None = None,
) -> dict:
    plans = preview_renames(db, source_id=source_id)
    if video_ids is not None:
        wanted = set(video_ids)
        plans = [p for p in plans if p.video_db_id in wanted]

    renamed = 0
    skipped = 0
    errors: list[str] = []
    folders: set[tuple[str, str]] = set()

    for plan in plans:
        if plan.needs_rename and plan.current_path and plan.new_path:
            v = db.get(Video, plan.video_db_id)
            media = "audio" if v is not None and _is_audio(v.source) else "video"
            folders.add((str(Path(plan.current_path).parent), media))
            folders.add((str(Path(plan.new_path).parent), media))
        if not plan.needs_rename:
            if plan.current_path:
                video = db.get(Video, plan.video_db_id)
                if video and video.source and not _is_audio(video.source):
                    p = Path(plan.current_path)
                    if p.exists():
                        _write_nfo_for(video, video.source, p)
            skipped += 1
            continue
        if not plan.current_path or not plan.new_path:
            skipped += 1
            continue
        src = Path(plan.current_path)
        try:
            if not src.exists():
                errors.append(f"{plan.youtube_id}: source missing")
                continue
            video = db.get(Video, plan.video_db_id)
            source = video.source if video else None
            if video and source:
                organize_downloaded_file(db, video, source, src)
                if video.file_path and Path(video.file_path).exists():
                    renamed += 1
                else:
                    errors.append(f"{plan.youtube_id}: organize failed")
            else:
                dst = Path(plan.new_path)
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() and dst.resolve() != src.resolve():
                    errors.append(f"{plan.youtube_id}: target already exists")
                    continue
                _move_with_sidecars(src, dst)
                if video:
                    video.file_path = str(dst)
                    db.add(video)
                renamed += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{plan.youtube_id}: {exc}")

    db.commit()
    return {
        "renamed": renamed,
        "skipped": skipped,
        "errors": errors,
        "planned": len(plans),
        "folders": sorted(folders),
    }
