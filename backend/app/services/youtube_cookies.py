"""Managed YouTube cookies.txt for Settings → YouTube sign-in."""
from __future__ import annotations

import re
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from ..config import get_config, set_config

COOKIE_FILENAME = "youtube-cookies.txt"
_GUIDE_URL = "https://www.youtube.com/robots.txt"


def cookies_file_path() -> Path:
    cfg = get_config()
    return Path(cfg.data_dir) / COOKIE_FILENAME


def _looks_like_netscape(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    if "youtube.com" not in raw.lower():
        return False
    if re.search(r"(?i)^#\s*(netscape|http\s+cookie)", raw, re.M):
        return True
    # Tab-separated cookie lines (domain \t flag \t path \t …)
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and "youtube" in parts[0].lower():
            return True
    return False


def status() -> dict:
    cfg = get_config()
    managed = cookies_file_path()
    configured = (cfg.ytdlp_cookies_path or "").strip()
    path = Path(configured) if configured else managed
    exists = path.is_file()
    size = path.stat().st_size if exists else 0
    mtime = None
    if exists:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    signed_in = bool(exists and size > 32)
    return {
        "signed_in": signed_in,
        "path": str(path) if exists or configured else str(managed),
        "managed_path": str(managed),
        "bytes": size,
        "mtime": mtime,
        "cookies_from_browser": (cfg.ytdlp_cookies_from_browser or "").strip() or None,
    }


def save_cookies_text(content: str) -> dict:
    text = (content or "").replace("\r\n", "\n").strip() + "\n"
    if not _looks_like_netscape(text):
        raise ValueError(
            "That does not look like a Netscape YouTube cookies.txt. "
            "Export youtube.com cookies (extension: Get cookies.txt LOCALLY or cookieZ) "
            "from a private window after signing in, then upload that file."
        )
    path = cookies_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    cfg = get_config()
    cfg.ytdlp_cookies_path = str(path)
    # Managed file replaces browser cookie reading (Chrome/Edge DPAPI fails on Windows).
    cfg.ytdlp_cookies_from_browser = ""
    set_config(cfg)
    return status()


def clear_cookies() -> dict:
    path = cookies_file_path()
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
    cfg = get_config()
    configured = (cfg.ytdlp_cookies_path or "").strip()
    if configured and Path(configured).resolve() == path.resolve():
        cfg.ytdlp_cookies_path = ""
        set_config(cfg)
    elif configured and not Path(configured).is_file():
        cfg.ytdlp_cookies_path = ""
        set_config(cfg)
    return status()


def open_sign_in_guide() -> dict:
    """Open robots.txt in the default browser (export cookies from this tab)."""
    webbrowser.open(_GUIDE_URL)
    return {"ok": True, "url": _GUIDE_URL}
