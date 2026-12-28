"""Keep managed yt-dlp + ffmpeg fresh (startup + ~daily).

Frozen installs cannot ``pip install -U`` into the bundle, so we maintain
``tools/yt-dlp(.exe)`` and ``tools/ffmpeg/`` next to the app.

Fallback downloads are checked against a published SHA-256 before anything is
executed. The previous binary is kept beside the new one for rollback.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import get_config
from ..paths import project_root

log = logging.getLogger("ytarr.ytdlp_update")

# Crash-loop guard only — scheduler still runs at startup + every 24h.
MIN_NETWORK_GAP_SEC = 15 * 60
_lock = threading.Lock()
_YTDLP_RELEASE_BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download"
_YTDLP_SUMS_URL = f"{_YTDLP_RELEASE_BASE}/SHA2-256SUMS"

# Month-end BtbN builds are retained; daily "latest" zips are not.
# Pin + checksum are bumped together in each ytarr release.
# Source: https://github.com/BtbN/FFmpeg-Builds/releases/tag/autobuild-2026-11-30-12-45
FFMPEG_RELEASE_TAG = "autobuild-2026-11-30-12-45"
FFMPEG_ASSET = "ffmpeg-N-129410-g7deb6639f9-win64-gpl-shared.zip"
FFMPEG_SHA256 = "0cad1b18be7c4b2f33bca6f64d2218259a04758fce08b0f7ca590b128176000e"
_FFMPEG_WIN_ZIP = (
    f"https://github.com/BtbN/FFmpeg-Builds/releases/download/{FFMPEG_RELEASE_TAG}/{FFMPEG_ASSET}"
)

_MAX_YTDLP_BYTES = 80_000_000
_MAX_FFMPEG_BYTES = 250_000_000
_MAX_SUMS_BYTES = 256_000
_SHA256_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")


def managed_ytdlp_path() -> Path:
    name = "yt-dlp.exe" if sys.platform.startswith("win") else "yt-dlp"
    return project_root() / "tools" / name


def managed_ffmpeg_dir() -> Path:
    return project_root() / "tools" / "ffmpeg"


def managed_ffmpeg_exe() -> Path:
    name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    return managed_ffmpeg_dir() / name


def ytdlp_backup_path(exe: Path | None = None) -> Path:
    exe = exe or managed_ytdlp_path()
    return exe.with_name(exe.name + ".prev")


def ffmpeg_backup_dir() -> Path:
    return project_root() / "tools" / "ffmpeg.prev"


def _stamp_path() -> Path:
    cfg = get_config()
    return Path(cfg.data_dir) / "ytdlp-update.json"


def _read_stamp() -> dict[str, Any]:
    path = _stamp_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_stamp(**fields: Any) -> None:
    path = _stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _read_stamp()
    data.update(fields)
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _hide_kwargs() -> dict[str, Any]:
    if sys.platform.startswith("win"):
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse a SHA256SUMS / checksums.sha256 file into {filename: hex digest}."""
    out: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _SHA256_LINE.match(line)
        if not match:
            continue
        name = Path(match.group(2).strip().strip('"')).name
        if name:
            out[name] = match.group(1).lower()
    return out


def _download_to(url: str, dest: Path, *, timeout: float, max_bytes: int) -> None:
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with httpx.stream("GET", url, follow_redirects=True, timeout=timeout) as resp:
        resp.raise_for_status()
        with dest.open("wb") as out:
            for chunk in resp.iter_bytes():
                written += len(chunk)
                if written > max_bytes:
                    raise RuntimeError(f"download exceeded {max_bytes} bytes")
                out.write(chunk)


def _fetch_text(url: str, *, timeout: float, max_bytes: int) -> str:
    import httpx

    with httpx.stream("GET", url, follow_redirects=True, timeout=timeout) as resp:
        resp.raise_for_status()
        chunks: list[bytes] = []
        written = 0
        for chunk in resp.iter_bytes():
            written += len(chunk)
            if written > max_bytes:
                raise RuntimeError("checksum file is too large")
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


def _keep_previous_file(current: Path, backup: Path) -> None:
    if not current.exists():
        return
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists():
        backup.unlink()
    shutil.copy2(current, backup)


def _restore_file(backup: Path, dest: Path) -> None:
    if backup.exists():
        shutil.copy2(backup, dest)


def _download_ytdlp_binary(dest: Path) -> None:
    """Download the official yt-dlp binary and install it only after the published hash matches."""
    asset = "yt-dlp.exe" if sys.platform.startswith("win") else "yt-dlp"
    url = f"{_YTDLP_RELEASE_BASE}/{asset}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    sums = parse_sha256sums(_fetch_text(_YTDLP_SUMS_URL, timeout=60.0, max_bytes=_MAX_SUMS_BYTES))
    expected = sums.get(asset)
    if not expected:
        raise RuntimeError(f"SHA2-256SUMS has no entry for {asset}")

    with tempfile.NamedTemporaryFile(delete=False, dir=str(dest.parent), suffix=".tmp") as tmp:
        tmp_path = Path(tmp.name)
    try:
        _download_to(url, tmp_path, timeout=120.0, max_bytes=_MAX_YTDLP_BYTES)
        actual = sha256_file(tmp_path)
        if actual != expected:
            raise RuntimeError("yt-dlp download failed SHA-256 verification")
        _keep_previous_file(dest, ytdlp_backup_path(dest))
        os.replace(tmp_path, dest)
        if not sys.platform.startswith("win"):
            dest.chmod(dest.stat().st_mode | 0o111)
    except Exception:
        if dest.exists() and ytdlp_backup_path(dest).exists():
            # Leave the previous working binary in place if replace never happened,
            # or restore it if a later step failed after replace.
            if sha256_file(dest) != expected:
                _restore_file(ytdlp_backup_path(dest), dest)
        raise
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _self_update_ytdlp(exe: Path) -> tuple[bool, str]:
    """Run official ``yt-dlp -U``. Returns (changed_or_ok, message)."""
    try:
        proc = subprocess.run(
            [str(exe), "-U"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            env={**os.environ, "PYTHONUTF8": "1"},
            **_hide_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        return False, out or f"exit {proc.returncode}"
    return True, out or "up to date"


def _ffmpeg_version(exe: Path) -> str | None:
    if not exe.exists():
        return None
    try:
        proc = subprocess.run(
            [str(exe), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            **_hide_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    line = (proc.stdout or "").strip().splitlines()
    return line[0].strip() if line else "unknown"


def _safe_extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    dest = dest.resolve()
    for info in zf.infolist():
        target = (dest / info.filename).resolve()
        try:
            target.relative_to(dest)
        except ValueError as exc:
            raise RuntimeError("ffmpeg archive contains an unsafe path") from exc
    zf.extractall(dest)


def _replace_ffmpeg_dir(staged: Path, dest_dir: Path) -> None:
    backup = ffmpeg_backup_dir()
    if dest_dir.exists():
        if backup.exists():
            shutil.rmtree(backup)
        dest_dir.rename(backup)
    try:
        staged.rename(dest_dir)
    except Exception:
        if backup.exists() and not dest_dir.exists():
            backup.rename(dest_dir)
        raise


def _download_ffmpeg(dest_dir: Path) -> str:
    """Download the pinned BtbN Windows shared build. Returns version string."""
    if not sys.platform.startswith("win"):
        raise RuntimeError("Automatic ffmpeg install is only supported on Windows")

    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ytarr-ffmpeg-") as tmp_name:
        tmp = Path(tmp_name)
        zip_path = tmp / "ffmpeg.zip"
        _download_to(_FFMPEG_WIN_ZIP, zip_path, timeout=300.0, max_bytes=_MAX_FFMPEG_BYTES)
        actual = sha256_file(zip_path)
        if actual != FFMPEG_SHA256:
            raise RuntimeError("ffmpeg download failed SHA-256 verification")
        extract_dir = tmp / "extract"
        extract_dir.mkdir()
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract_zip(zf, extract_dir)
        found = next(extract_dir.rglob("ffmpeg.exe"), None)
        if not found:
            raise RuntimeError("ffmpeg.exe not found in downloaded archive")
        staged = tmp / "staged"
        staged.mkdir()
        bin_dir = found.parent
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            src = bin_dir / name
            if src.exists():
                shutil.copy2(src, staged / name)
        for dll in bin_dir.glob("*.dll"):
            shutil.copy2(dll, staged / dll.name)
        version = _ffmpeg_version(staged / "ffmpeg.exe")
        if not version:
            raise RuntimeError("verified ffmpeg archive did not produce a working ffmpeg.exe")
        _replace_ffmpeg_dir(staged, dest_dir)

    return version or "installed"


def _ensure_ffmpeg(*, refresh: bool = True) -> dict[str, Any]:
    """Verify tools/ffmpeg works; install the pinned build when missing, broken, or outdated."""
    exe = managed_ffmpeg_exe()
    dest = managed_ffmpeg_dir()
    result: dict[str, Any] = {"ok": False, "path": str(exe), "pin": FFMPEG_RELEASE_TAG}

    if not sys.platform.startswith("win"):
        from . import ytdlp as ytdlp_svc

        resolved = ytdlp_svc.resolve_ffmpeg()
        if resolved and resolved.exists():
            result["ok"] = True
            result["action"] = "existing"
            result["path"] = str(resolved)
            result["version"] = _ffmpeg_version(resolved)
            return result
        result["error"] = "automatic ffmpeg update is Windows-only; install ffmpeg on PATH"
        return result

    current = _ffmpeg_version(exe)
    stamp = _read_stamp()
    pin_matches = stamp.get("ffmpeg_pin") == FFMPEG_RELEASE_TAG
    needs_install = current is None
    needs_pin_upgrade = bool(refresh and current and not pin_matches)
    if not needs_install and not needs_pin_upgrade:
        result["ok"] = True
        result["action"] = "ok"
        result["version"] = current
        return result

    try:
        if needs_install:
            log.info("ffmpeg missing/broken — downloading pinned %s to %s", FFMPEG_RELEASE_TAG, dest)
            result["action"] = "downloaded"
        else:
            log.info("Updating ffmpeg to pinned %s in %s", FFMPEG_RELEASE_TAG, dest)
            result["action"] = "refreshed"
        version = _download_ffmpeg(dest)
        result["ok"] = True
        result["version"] = version
        log.info("ffmpeg %s → %s", result["action"], version)
    except Exception as exc:
        result["error"] = str(exc)
        if current:
            result["ok"] = True
            result["action"] = "kept-existing"
            result["version"] = current
            result["refresh_error"] = str(exc)
            log.warning("ffmpeg refresh failed (%s); keeping existing %s", exc, current)
        else:
            log.error("ffmpeg install failed: %s", exc)
    return result


def _update_ytdlp() -> dict[str, Any]:
    exe = managed_ytdlp_path()
    result: dict[str, Any] = {"ok": False, "path": str(exe)}

    if not exe.exists():
        log.info("Downloading yt-dlp to %s", exe)
        try:
            _download_ytdlp_binary(exe)
        except Exception as exc:
            result["error"] = f"download failed: {exc}"
            return result
        result["action"] = "downloaded"
    else:
        _keep_previous_file(exe, ytdlp_backup_path(exe))
        ok, msg = _self_update_ytdlp(exe)
        if not ok:
            log.warning("yt-dlp -U failed (%s); re-downloading", msg)
            try:
                _download_ytdlp_binary(exe)
                result["action"] = "redownloaded"
                result["prior_error"] = msg
            except Exception as exc:
                _restore_file(ytdlp_backup_path(exe), exe)
                result["error"] = f"update failed: {msg}; redownload: {exc}"
                return result
        else:
            result["action"] = "self-updated"
            result["detail"] = msg[:500]

    try:
        from . import ytdlp as ytdlp_svc

        ytdlp_svc.invalidate_version_cache()
        ok, version, err = ytdlp_svc.get_version()
        result["ytdlp_ok"] = ok
        result["version"] = version
        if err:
            result["version_error"] = err
        if not ok and ytdlp_backup_path(exe).exists():
            log.warning("new yt-dlp failed version check; rolling back")
            _restore_file(ytdlp_backup_path(exe), exe)
            ytdlp_svc.invalidate_version_cache()
            ok, version, err = ytdlp_svc.get_version()
            result["ytdlp_ok"] = ok
            result["version"] = version
            result["rolled_back"] = True
            if err:
                result["version_error"] = err
    except Exception as exc:
        result["version_error"] = str(exc)

    result["ok"] = True
    log.info("yt-dlp update %s version=%s", result.get("action"), result.get("version"))
    return result


def maybe_update_ytdlp(*, force: bool = False) -> dict[str, Any]:
    """Ensure managed yt-dlp and ffmpeg are present and current.

    Safe to call from the scheduler. Skips if last successful check was recent
    unless ``force`` is True. ffmpeg is replaced only when missing, broken, or
    the pinned release tag changed.
    """
    if not _lock.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "already running"}

    try:
        stamp = _read_stamp()
        last_wall = stamp.get("last_check_unix")
        now_unix = time.time()
        if not force and isinstance(last_wall, (int, float)):
            if now_unix - float(last_wall) < MIN_NETWORK_GAP_SEC:
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": "checked recently",
                    "seconds_remaining": round(
                        MIN_NETWORK_GAP_SEC - (now_unix - float(last_wall))
                    ),
                }

        ytdlp_result = _update_ytdlp()
        ffmpeg_result = _ensure_ffmpeg(refresh=True)

        ok = bool(ytdlp_result.get("ok")) and bool(ffmpeg_result.get("ok"))
        err_parts = []
        if ytdlp_result.get("error"):
            err_parts.append(f"yt-dlp: {ytdlp_result['error']}")
        if ffmpeg_result.get("error") and not ffmpeg_result.get("ok"):
            err_parts.append(f"ffmpeg: {ffmpeg_result['error']}")

        stamp_fields: dict[str, Any] = dict(
            last_check_unix=now_unix,
            last_ok=ok,
            last_error="; ".join(err_parts) if err_parts else None,
            last_action=ytdlp_result.get("action"),
            version=ytdlp_result.get("version"),
            ffmpeg_action=ffmpeg_result.get("action"),
            ffmpeg_version=ffmpeg_result.get("version"),
            ffmpeg_path=ffmpeg_result.get("path"),
        )
        if ffmpeg_result.get("ok") and ffmpeg_result.get("action") in {
            "downloaded",
            "refreshed",
            "ok",
        }:
            if ffmpeg_result.get("action") in {"downloaded", "refreshed"} or stamp.get("ffmpeg_pin") == FFMPEG_RELEASE_TAG:
                stamp_fields["ffmpeg_pin"] = FFMPEG_RELEASE_TAG
            elif ffmpeg_result.get("action") == "ok" and not stamp.get("ffmpeg_pin"):
                # Existing install still on an older unpinned binary; leave pin unset
                # so the next refresh upgrades to the dated build.
                pass
        _write_stamp(**stamp_fields)
        return {
            "ok": ok,
            "ytdlp": ytdlp_result,
            "ffmpeg": ffmpeg_result,
        }
    finally:
        _lock.release()
