"""Plex Media Server Connect — Arr-style library refresh after import."""

from __future__ import annotations

import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from ..config import get_config

log = logging.getLogger("ytarr.plex")

_lock = threading.Lock()
_pending: dict[str, float] = {}  # key -> earliest fire time
_timer: threading.Timer | None = None


def _cfg_enabled() -> bool:
    cfg = get_config()
    return bool(getattr(cfg, "plex_enabled", False)) and bool(
        (getattr(cfg, "plex_url", "") or "").strip()
    ) and bool((getattr(cfg, "plex_token", "") or "").strip())


def _base_url() -> str:
    return (get_config().plex_url or "").strip().rstrip("/")


def _token() -> str:
    return (get_config().plex_token or "").strip()


def _request(
    path: str,
    *,
    params: dict[str, str] | None = None,
    method: str = "GET",
    timeout: float = 30,
    base_url: str | None = None,
    token: str | None = None,
) -> tuple[int, bytes]:
    q = dict(params or {})
    q["X-Plex-Token"] = (token if token is not None else _token()).strip()
    root = (base_url if base_url is not None else _base_url()).strip().rstrip("/")
    url = f"{root}{path}?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(
        url,
        method=method,
        headers={
            "Accept": "application/xml",
            "X-Plex-Client-Identifier": "ytarr",
            "X-Plex-Product": "ytarr",
            "X-Plex-Version": "1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status), resp.read() or b""
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return int(exc.code), body or str(exc).encode()


def list_sections(
    *,
    plex_url: str | None = None,
    plex_token: str | None = None,
) -> list[dict[str, Any]]:
    """Return Plex library sections (id, title, type, locations)."""
    base = (plex_url if plex_url is not None else _base_url()).strip().rstrip("/")
    tok = (plex_token if plex_token is not None else _token()).strip()
    if not tok or not base:
        raise ValueError("Plex URL and token required")
    code, body = _request("/library/sections", base_url=base, token=tok)
    if code >= 400:
        raise ValueError(f"Plex sections failed ({code}): {body[:200]!r}")
    root = ET.fromstring(body)
    out: list[dict[str, Any]] = []
    for el in root.findall("Directory"):
        locs = [loc.get("path") or "" for loc in el.findall("Location") if loc.get("path")]
        out.append(
            {
                "id": el.get("key") or el.get("id") or "",
                "title": el.get("title") or "Untitled",
                "type": el.get("type") or "",
                "agent": el.get("agent") or "",
                "locations": locs,
            }
        )
    return out


def test_connection(
    *,
    plex_url: str | None = None,
    plex_token: str | None = None,
) -> dict[str, Any]:
    """Verify token against /identity and list sections."""
    base = (plex_url if plex_url is not None else _base_url()).strip().rstrip("/")
    tok = (plex_token if plex_token is not None else _token()).strip()
    if not base:
        return {"ok": False, "error": "Plex URL is empty"}
    if not tok:
        return {"ok": False, "error": "Plex token is empty"}
    code, body = _request("/identity", base_url=base, token=tok)
    if code >= 400:
        return {"ok": False, "error": f"Plex identity HTTP {code}: {body[:180]!r}"}
    try:
        sections = list_sections(plex_url=base, plex_token=tok)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    machine = ""
    try:
        root = ET.fromstring(body)
        machine = root.get("machineIdentifier") or ""
    except ET.ParseError:
        pass
    return {
        "ok": True,
        "machine_identifier": machine,
        "sections": sections,
        "section_count": len(sections),
    }


def map_host_path_to_plex(host_path: str | Path) -> str:
    """Apply path_mappings so Plex sees the path it expects.

    The separator style follows the Plex side: a ``/data/...`` mapping yields forward
    slashes, a ``D:\\...`` mapping (or no mapping — Plex on this PC) keeps backslashes.
    Plex matches partial-scan paths against its library locations literally.
    """
    cfg = get_config()
    text = str(host_path)
    norm = text.replace("/", "\\")
    best: tuple[int, str] | None = None
    for mapping in getattr(cfg, "path_mappings", None) or []:
        host = (mapping.host_path or "").strip().rstrip("\\/")
        plex = (mapping.plex_path or "").strip().rstrip("\\/")
        if not host or not plex:
            continue
        host_n = host.replace("/", "\\")
        if norm.lower() == host_n.lower() or norm.lower().startswith(host_n.lower() + "\\"):
            rest = norm[len(host_n) :].lstrip("\\")
            posix = "/" in plex and "\\" not in plex
            sep = "/" if posix else "\\"
            mapped = plex + (sep + rest.replace("\\", sep) if rest else "")
            if best is None or len(host_n) > best[0]:
                best = (len(host_n), mapped)
    if best:
        return best[1]
    return norm if (len(norm) > 1 and norm[1] == ":") or norm.startswith("\\\\") else text


def _norm_path(p: str) -> str:
    return p.replace("/", "\\").rstrip("\\").lower()


def list_episodes(section_id: str, *, page_size: int = 1000) -> list[dict[str, Any]]:
    """Every episode in a TV section with its file path, keys and watch state."""
    sid = (section_id or "").strip()
    out: list[dict[str, Any]] = []
    if not sid:
        return out
    start = 0
    while True:
        code, body = _request(
            f"/library/sections/{sid}/all",
            params={
                "type": "4",
                "X-Plex-Container-Start": str(start),
                "X-Plex-Container-Size": str(page_size),
            },
            timeout=120,
        )
        if code >= 400:
            raise ValueError(f"Plex episode list failed ({code})")
        root = ET.fromstring(body)
        items = root.findall("Video")
        for el in items:
            files = [
                part.get("file") or ""
                for media in el.findall("Media")
                for part in media.findall("Part")
                if part.get("file")
            ]
            out.append(
                {
                    "rating_key": el.get("ratingKey") or "",
                    "season_key": el.get("parentRatingKey") or "",
                    "show_key": el.get("grandparentRatingKey") or "",
                    "season_index": int(el.get("parentIndex") or 0),
                    "title": el.get("title") or "",
                    "summary": el.get("summary") or "",
                    "originally_available_at": el.get("originallyAvailableAt") or "",
                    "view_count": int(el.get("viewCount") or 0),
                    "last_viewed_at": int(el.get("lastViewedAt") or 0),
                    "files": files,
                }
            )
        total = int(root.get("totalSize") or root.get("size") or 0)
        start += len(items)
        if not items or start >= total:
            break
    return out


def edit_item(section_id: str, rating_key: str, item_type: int, fields: dict[str, str]) -> bool:
    """Set and lock metadata fields (title, summary, originallyAvailableAt, …)."""
    params: dict[str, str] = {"type": str(item_type), "id": rating_key}
    for name, value in fields.items():
        params[f"{name}.value"] = value
        params[f"{name}.locked"] = "1"
    code, body = _request(f"/library/sections/{section_id}/all", params=params, method="PUT")
    if code >= 400:
        log.warning("Plex edit %s failed (%s): %r", rating_key, code, body[:200])
    return code < 400


def upload_poster(rating_key: str, image: Path) -> bool:
    try:
        data = image.read_bytes()
    except OSError:
        return False
    q = urllib.parse.urlencode({"X-Plex-Token": _token()})
    req = urllib.request.Request(
        f"{_base_url()}/library/metadata/{rating_key}/posters?{q}",
        data=data,
        method="POST",
        headers={"X-Plex-Client-Identifier": "ytarr", "Content-Type": "image/jpeg"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            return int(resp.status) < 400
    except Exception as exc:  # noqa: BLE001
        log.warning("Plex poster upload failed for %s: %s", rating_key, exc)
        return False


def refresh_metadata(rating_key: str) -> bool:
    code, _ = _request(f"/library/metadata/{rating_key}/refresh", method="PUT")
    return code < 400


def refresh_show_metadata(show_folder: str | Path, *, media_type: str = "video") -> bool:
    """Re-read local artwork for the show living in ``show_folder`` (after poster changes)."""
    if not _cfg_enabled() or (media_type or "video") == "audio":
        return False
    sid = _section_for_media("video")
    if not sid:
        return False
    prefix = _norm_path(map_host_path_to_plex(show_folder)) + "\\"
    try:
        for ep in list_episodes(sid):
            if any(_norm_path(f).startswith(prefix) for f in ep["files"]):
                return refresh_metadata(ep["show_key"])
    except Exception as exc:  # noqa: BLE001
        log.debug("Plex show refresh skipped: %s", exc)
    return False


def health_warnings() -> list[str]:
    """Settings → Connect checks: library root in section, TV type, Personal Media agent."""
    cfg = get_config()
    if not getattr(cfg, "plex_enabled", False):
        return []
    out: list[str] = []
    if not _cfg_enabled():
        return ["Plex is enabled but the URL or token is empty."]
    try:
        sections = {s["id"]: s for s in list_sections()}
    except Exception as exc:  # noqa: BLE001
        return [f"Could not reach Plex: {exc}"]
    checks = (
        ("video", str(cfg.plex_video_section_id or "").strip(), cfg.library_root, "show"),
        ("music", str(cfg.plex_music_section_id or "").strip(), cfg.music_library_root, "artist"),
    )
    for label, sid, root, want_type in checks:
        if not sid:
            if label == "video":
                out.append("No Plex video library selected — downloads won't trigger Plex scans.")
            continue
        sec = sections.get(sid)
        if not sec:
            out.append(f"Plex {label} library id {sid} no longer exists.")
            continue
        if sec["type"] != want_type:
            kind = "TV Shows" if want_type == "show" else "Music"
            out.append(f"Plex library \"{sec['title']}\" is type {sec['type']}; use a {kind} library.")
        if label == "video" and sec["agent"] and "personalmedia" not in sec["agent"].replace(" ", "").lower():
            out.append(
                f"Plex library \"{sec['title']}\" uses agent {sec['agent']}; "
                "Personal Media Shows works best for YouTube episodes."
            )
        mapped = _norm_path(map_host_path_to_plex(root))
        locs = [_norm_path(p) for p in sec["locations"]]
        if not any(mapped == loc or mapped.startswith(loc + "\\") for loc in locs):
            out.append(
                f"{label.title()} root {root} is not inside Plex library \"{sec['title']}\" "
                f"({', '.join(sec['locations']) or 'no folders'}). Add it in Plex or set a path mapping."
            )
    return out


def _section_for_media(media_type: str) -> str:
    cfg = get_config()
    if (media_type or "video").lower() == "audio":
        return str(getattr(cfg, "plex_music_section_id", "") or "").strip()
    return str(getattr(cfg, "plex_video_section_id", "") or "").strip()


def refresh_section(section_id: str, *, path: str | None = None) -> dict[str, Any]:
    sid = (section_id or "").strip()
    if not sid:
        return {"ok": False, "error": "No Plex section id"}
    params: dict[str, str] = {}
    if path:
        params["path"] = path
    code, body = _request(f"/library/sections/{sid}/refresh", params=params)
    ok = code < 400
    if ok:
        log.info("Plex refresh section=%s path=%s", sid, path or "(full)")
    else:
        log.warning("Plex refresh failed section=%s code=%s body=%r", sid, code, body[:200])
    return {"ok": ok, "status": code, "section_id": sid, "path": path}


def empty_trash(section_id: str) -> dict[str, Any]:
    sid = (section_id or "").strip()
    if not sid:
        return {"ok": False, "error": "No Plex section id"}
    code, body = _request(f"/library/sections/{sid}/emptyTrash", method="PUT")
    if code >= 400:
        log.warning("Plex empty trash failed section=%s code=%s body=%r", sid, code, body[:200])
    return {"ok": code < 400, "status": code}


# Sections whose next flush should also empty trash (ytarr removed/replaced files)
_trash_sections: set[str] = set()
# Plex scans run async after /refresh returns — wait before follow-up API work
_POST_SCAN_DELAY = 90.0


def _after_scan(sections: set[str], trash: set[str]) -> None:
    cfg = get_config()
    for sid in trash:
        if getattr(cfg, "plex_empty_trash", False):
            try:
                empty_trash(sid)
            except Exception as exc:  # noqa: BLE001
                log.warning("Plex empty trash error: %s", exc)
    video_sid = str(getattr(cfg, "plex_video_section_id", "") or "").strip()
    if video_sid and video_sid in sections:
        try:
            from . import plex_metadata

            plex_metadata.sync_section(video_sid)
        except Exception as exc:  # noqa: BLE001
            log.warning("Plex metadata sync error: %s", exc)


def _flush_pending() -> None:
    global _timer
    with _lock:
        _timer = None
        now = time.monotonic()
        ready = [k for k, t in _pending.items() if t <= now]
        for k in ready:
            _pending.pop(k, None)
        still = {k: t for k, t in _pending.items() if t > now}
        _pending.clear()
        _pending.update(still)
        if still:
            delay = max(0.5, min(still.values()) - now)
            _timer = threading.Timer(delay, _flush_pending)
            _timer.daemon = True
            _timer.start()
        jobs = list(ready)
        refreshed = {k.partition("|")[0] for k in jobs}
        trash = {s for s in _trash_sections if s in refreshed}
        _trash_sections.difference_update(trash)

    for key in jobs:
        # key = "sectionId|pathOr*"
        sid, _, path = key.partition("|")
        refresh_path = None if path == "*" else path
        try:
            refresh_section(sid, path=refresh_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("Plex refresh error: %s", exc)
    if refreshed:
        t = threading.Timer(_POST_SCAN_DELAY, _after_scan, args=(refreshed, trash))
        t.daemon = True
        t.start()


def schedule_refresh(
    *,
    host_file_path: str | Path | None = None,
    media_type: str = "video",
    force_section: str | None = None,
    removed: bool = False,
) -> None:
    """Debounced, path-scoped Plex refresh (whole section when no path).

    ``removed`` marks that ytarr deleted/replaced files so the optional Empty Trash runs.
    """
    if not _cfg_enabled():
        return
    sid = (force_section or _section_for_media(media_type) or "").strip()
    if not sid:
        log.debug("Plex enabled but no section id for media_type=%s", media_type)
        return

    plex_path: str | None = None
    if host_file_path:
        p = Path(host_file_path)
        folder = p if p.is_dir() else p.parent
        plex_path = map_host_path_to_plex(folder)

    cfg = get_config()
    debounce = max(5, int(getattr(cfg, "plex_refresh_debounce_seconds", 45) or 45))
    key = f"{sid}|{plex_path or '*'}"
    fire_at = time.monotonic() + debounce

    global _timer
    with _lock:
        if removed:
            _trash_sections.add(sid)
        # Trailing debounce: keep delaying until activity stops
        _pending[key] = fire_at
        if _timer is not None:
            try:
                _timer.cancel()
            except Exception:
                pass
            _timer = None
        delay = max(0.1, fire_at - time.monotonic())
        _timer = threading.Timer(delay, _flush_pending)
        _timer.daemon = True
        _timer.start()


def notify_library_changed(
    *,
    host_file_path: str | Path | None = None,
    media_type: str = "video",
    removed: bool = False,
) -> None:
    """Public hook: schedule Plex refresh (+ optional webhook)."""
    schedule_refresh(host_file_path=host_file_path, media_type=media_type, removed=removed)
    try:
        from . import notify

        notify.on_library_import(host_file_path=host_file_path, media_type=media_type)
    except Exception:
        pass
