"""Jellyfin / Kodi / Emby NFO sidecars (opt-in: Settings → write_nfo).

Plex does not read NFO files; it gets metadata from embedded tags and the Plex API
push in plex_metadata.py. TV libraries in Jellyfin/Kodi expect ``<episodedetails>``
per episode and ``tvshow.nfo`` in the show folder.
"""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path

from ..models import MonitoredSource, Video

log = logging.getLogger("ytarr.nfo")

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_text(value: str | None, *, max_len: int = 8000) -> str:
    text = _CTRL.sub("", (value or "").strip())
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return html.escape(text, quote=False)


def nfo_path_for(media_file: Path) -> Path:
    return media_file.with_suffix(".nfo")


def _write(dest: Path, lines: list[str]) -> Path | None:
    try:
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return dest
    except OSError as exc:
        log.warning("Failed to write NFO %s: %s", dest, exc)
        return None


def write_episode_nfo(
    media_file: Path,
    video: Video,
    source: MonitoredSource | None = None,
    *,
    description: str | None = None,
) -> Path | None:
    if not media_file or not media_file.exists():
        return None
    plot = (description or getattr(video, "description", None) or "").strip()
    title = (video.title or media_file.stem or "Untitled").strip()
    show = (source.title or source.folder_name or "").strip() if source else ""
    season = int(getattr(source, "season_number", None) or 1) if source else 1
    episode = int(getattr(video, "episode_number", None) or 0) or None

    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        "<episodedetails>",
        f"  <title>{_xml_text(title, max_len=500)}</title>",
    ]
    if show:
        lines.append(f"  <showtitle>{_xml_text(show, max_len=200)}</showtitle>")
    lines.append(f"  <season>{season}</season>")
    if episode is not None:
        lines.append(f"  <episode>{episode}</episode>")
    if plot:
        lines.append(f"  <plot>{_xml_text(plot)}</plot>")
    if video.published_at:
        day = video.published_at.strftime("%Y-%m-%d")
        lines.append(f"  <aired>{day}</aired>")
        lines.append(f"  <premiered>{day}</premiered>")
        lines.append(f"  <year>{video.published_at.year}</year>")
    if video.duration:
        lines.append(f"  <runtime>{max(1, int(video.duration) // 60)}</runtime>")
    lines.append(
        f'  <uniqueid type="youtube" default="true">{_xml_text(video.video_id, max_len=64)}</uniqueid>'
    )
    lines.append("</episodedetails>")
    return _write(nfo_path_for(media_file), lines)


def write_tvshow_nfo(show_folder: Path, source: MonitoredSource) -> Path | None:
    if not show_folder.is_dir():
        return None
    title = (source.title or source.folder_name or "Unknown").strip()
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        "<tvshow>",
        f"  <title>{_xml_text(title, max_len=500)}</title>",
        f"  <studio>YouTube</studio>",
    ]
    desc = (source.description or "").strip()
    if desc:
        lines.append(f"  <plot>{_xml_text(desc)}</plot>")
    if source.yt_id:
        lines.append(
            f'  <uniqueid type="youtube" default="true">{_xml_text(source.yt_id, max_len=128)}</uniqueid>'
        )
    lines.append("</tvshow>")
    return _write(show_folder / "tvshow.nfo", lines)
