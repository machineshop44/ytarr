"""Managed YouTube cookies.txt for Settings -> YouTube cookies.

The file is a live Google session: it is written only to data_dir, locked to the
current OS user, and its contents are never logged or returned by any API.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..config import get_config, set_config
from .path_policy import restrict_to_owner

COOKIE_FILENAME = "youtube-cookies.txt"
MAX_COOKIE_BYTES = 2_000_000
_ALLOWED_DOMAINS = ("youtube.com", "google.com", "googlevideo.com", "youtube-nocookie.com")


def cookies_file_path() -> Path:
    cfg = get_config()
    return Path(cfg.data_dir) / COOKIE_FILENAME


def validate_netscape(text: str) -> str:
    """Return normalized text or raise ValueError (message never echoes content)."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in raw:
        raise ValueError("That file is binary, not a cookies.txt.")
    if len(raw.encode("utf-8", errors="ignore")) > MAX_COOKIE_BYTES:
        raise ValueError("That file is too large to be a cookies.txt (limit ~2 MB).")
    good = 0
    out_lines: list[str] = []
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") and not stripped.startswith("#HttpOnly_"):
            out_lines.append(line.rstrip())
            continue
        parts = line.rstrip("\n").split("\t")
        if len(parts) == 6:  # exporters that drop the trailing tab of an empty value
            parts.append("")
        if len(parts) != 7:
            raise ValueError(
                "Not Netscape cookies.txt format (each cookie line needs 7 tab-separated fields)."
            )
        out_lines.append("\t".join(parts))
        domain = parts[0].removeprefix("#HttpOnly_").lstrip(".").lower()
        if parts[1].upper() not in {"TRUE", "FALSE"} or parts[3].upper() not in {"TRUE", "FALSE"}:
            raise ValueError("Not Netscape cookies.txt format (bad TRUE/FALSE field).")
        if not parts[2].startswith("/"):
            raise ValueError("Not Netscape cookies.txt format (bad path field).")
        try:
            int(parts[4] or "0")
        except ValueError:
            raise ValueError("Not Netscape cookies.txt format (bad expiry field).") from None
        if any(domain == d or domain.endswith("." + d) for d in _ALLOWED_DOMAINS):
            good += 1
    if good == 0:
        raise ValueError(
            "No youtube.com cookies found. Export cookies for youtube.com from a browser "
            "that is signed in, then upload that file."
        )
    return "\n".join(out_lines) + "\n"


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
    text = validate_netscape(content)
    path = cookies_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    restrict_to_owner(path)
    cfg = get_config()
    cfg.ytdlp_cookies_path = str(path)
    # Managed file replaces browser cookie reading (Chrome/Edge DPAPI fails on Windows).
    cfg.ytdlp_cookies_from_browser = ""
    set_config(cfg)
    try:
        from . import applog

        applog.log_info("YouTube cookies file updated (contents not logged)", source="settings")
    except Exception:  # noqa: BLE001
        pass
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
