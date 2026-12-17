"""Stage folder under the library: hide it on Windows and drop leftovers."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

INCOMING_DIRNAME = ".ytarr-incoming"
# Media and in-progress downloads stay. Subtitles, thumbnails, and nfo do not.
_KEEP_SUFFIXES = frozenset(
    {
        ".mkv",
        ".mp4",
        ".m4v",
        ".webm",
        ".mov",
        ".avi",
        ".m4a",
        ".mp3",
        ".opus",
        ".ogg",
        ".flac",
        ".wav",
        ".part",
        ".ytdl",
        ".temp",
    }
)
_KEEP_AGE_SEC = 6 * 60 * 60
# An empty folder is either a just-created download or a leftover. Give a new
# folder a few minutes so a concurrent download is not deleted before yt-dlp writes.
_EMPTY_GRACE_SEC = 15 * 60


def incoming_root(library_root: Path) -> Path:
    return library_root / INCOMING_DIRNAME


def hide_incoming(path: Path) -> None:
    """Windows Explorer shows a leading-dot folder unless it is hidden+system."""
    if sys.platform != "win32" or not path.exists():
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            ["attrib", "+h", "+s", str(path)],
            check=False,
            capture_output=True,
            creationflags=flags,
        )
    except OSError:
        pass


def ensure_incoming(library_root: Path) -> Path:
    root = incoming_root(library_root)
    root.mkdir(parents=True, exist_ok=True)
    ignore = root / ".plexignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    hide_incoming(root)
    return root


def _is_keeper(path: Path) -> bool:
    name = path.name.lower()
    if path.suffix.lower() in _KEEP_SUFFIXES:
        return True
    return name.endswith(".part") or name.endswith(".ytdl") or name.endswith(".temp")


def _recent(path: Path, *, now: float, max_age: float) -> bool:
    try:
        return now - path.stat().st_mtime < max_age
    except OSError:
        return True


def _folder_is_busy(folder: Path, *, now: float, max_age: float) -> bool:
    try:
        files = [child for child in folder.rglob("*") if child.is_file()]
    except OSError:
        return True
    if not files:
        return _recent(folder, now=now, max_age=_EMPTY_GRACE_SEC)
    for child in files:
        if _recent(child, now=now, max_age=max_age):
            return True
        if _is_keeper(child):
            return True
    return False


def sweep_incoming(library_root: Path, *, min_age_sec: float = _KEEP_AGE_SEC) -> int:
    """Delete per-video folders that are only leftovers. Never removes .plexignore."""
    root = incoming_root(library_root)
    if not root.is_dir():
        return 0
    hide_incoming(root)
    now = time.time()
    removed = 0
    try:
        children = list(root.iterdir())
    except OSError:
        return 0
    for child in children:
        if child.name == ".plexignore" or not child.is_dir():
            continue
        if _folder_is_busy(child, now=now, max_age=min_age_sec):
            continue
        try:
            shutil.rmtree(child)
            removed += 1
        except OSError:
            pass
    hide_incoming(root)
    return removed


def sweep_configured_libraries() -> int:
    from ..config import get_config

    cfg = get_config()
    total = 0
    seen: set[str] = set()
    for raw in (getattr(cfg, "library_root", "") or "", getattr(cfg, "music_library_root", "") or ""):
        text = str(raw).strip()
        if not text:
            continue
        try:
            path = Path(text)
            key = str(path.resolve()) if path.exists() else str(path)
        except OSError:
            path = Path(text)
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_dir():
            total += sweep_incoming(path)
    return total
