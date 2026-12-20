"""Path / executable validation shared by Settings, image routes and manual import.

Rules are deliberately forgiving for values that are *already saved* (grandfathered)
so an upgrade can never break a running install.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_YTDLP_NAMES = {
    "yt-dlp",
    "yt-dlp.exe",
    "yt-dlp_x86.exe",
    "yt-dlp_linux",
    "yt-dlp_macos",
    "yt-dlp_min.exe",
}
_FFMPEG_NAMES = {"ffmpeg", "ffmpeg.exe"}
_YTDLP_ALIASES = {"yt-dlp", "yt_dlp"}


def _norm(value: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(str(value)))


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """True when ``path`` is ``root`` or inside it (case-insensitive on Windows).

    Replaces ``str(path).startswith(str(root))`` which accepts sibling prefixes
    such as ``C:\\lib`` vs ``C:\\library-evil``.
    """
    try:
        p = _norm(path)
        r = _norm(root)
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False


def _abs(value: str) -> Path:
    p = Path(value)
    if not p.is_absolute():
        from ..config import ROOT_DIR

        p = ROOT_DIR / p
    return p


def _same(a: str, b: str) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return False
    try:
        return _norm(_abs(a)) == _norm(_abs(b))
    except OSError:
        return a == b


def _managed_tools_dir() -> Path | None:
    try:
        from ..paths import project_root

        return project_root() / "tools"
    except Exception:  # noqa: BLE001
        return None


def _in_managed_tools(p: Path) -> bool:
    tools = _managed_tools_dir()
    return bool(tools and is_within(p, tools))


def validate_ytdlp_path(value: str | None, current: str = "") -> str:
    """Return the cleaned value or raise ValueError."""
    raw = (value or "").strip()
    if not raw or raw in _YTDLP_ALIASES:
        return raw
    if _same(raw, current):
        return raw
    p = Path(raw)
    # bare command name, e.g. "yt-dlp.exe" resolved via PATH
    if not p.is_absolute() and p.parent == Path("."):
        if p.name.lower() in _YTDLP_NAMES:
            return raw
        raise ValueError("yt-dlp path must point to yt-dlp or yt-dlp.exe")
    p = _abs(raw)
    if _in_managed_tools(p) and p.name.lower() in _YTDLP_NAMES:
        return raw
    if p.name.lower() not in _YTDLP_NAMES:
        raise ValueError("yt-dlp path must point to yt-dlp or yt-dlp.exe")
    if not p.is_file():
        raise ValueError("yt-dlp path does not exist")
    return raw


def validate_ffmpeg_path(value: str | None, current: str = "") -> str:
    raw = (value or "").strip()
    if not raw:
        return raw
    if _same(raw, current):
        return raw
    p = _abs(raw)
    if p.is_dir():
        exe = p / ("ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg")
        if exe.is_file():
            return raw
        raise ValueError("ffmpeg folder does not contain ffmpeg")
    if _in_managed_tools(p) and p.name.lower() in _FFMPEG_NAMES:
        return raw
    if p.name.lower() not in _FFMPEG_NAMES:
        raise ValueError("ffmpeg path must point to ffmpeg or ffmpeg.exe (or the folder holding it)")
    if not p.is_file():
        raise ValueError("ffmpeg path does not exist")
    return raw


def validate_cookies_path(value: str | None, current: str = "", managed: str = "") -> str:
    """Cookies file must be a .txt file. yt-dlp writes the jar back to this path."""
    raw = (value or "").strip()
    if not raw:
        return raw
    if _same(raw, current) or _same(raw, managed):
        return raw
    p = _abs(raw)
    if p.suffix.lower() != ".txt":
        raise ValueError("Cookies file must be a .txt file")
    if p.exists() and not p.is_file():
        raise ValueError("Cookies path must be a file, not a folder")
    return raw


def restrict_to_owner(path: Path) -> None:
    """Best effort: only the current user can read/write ``path``."""
    try:
        if sys.platform.startswith("win"):
            user = os.environ.get("USERNAME") or ""
            domain = os.environ.get("USERDOMAIN") or ""
            who = f"{domain}\\{user}" if domain and user else user
            if not who:
                return
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{who}:(F)"],
                capture_output=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        else:
            os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001
        pass
