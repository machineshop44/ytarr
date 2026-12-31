from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from urllib.request import urlopen

from ..config import get_config


PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%"
)

_which_cache: dict[str, str | None] = {}
_FFMPEG_UNSET = object()
_ffmpeg_resolved: Any = _FFMPEG_UNSET
_js_runtime_cached: list[str] | None = None
_ssl_ctx: Any = None
_ssl_ctx_nocheck: Any = None
_ssl_ctx_key: bool | None = None


def _which(cmd: str) -> str | None:
    if cmd not in _which_cache:
        _which_cache[cmd] = shutil.which(cmd)
    return _which_cache[cmd]


class YtDlpError(RuntimeError):
    pass


@dataclass
class PlaylistEntry:
    video_id: str
    title: str
    published_at: datetime | None = None
    duration: int | None = None
    thumbnail_url: str | None = None
    url: str | None = None
    playlist_index: int | None = None
    description: str | None = None


# yt-dlp availability values we cannot download without special auth/cookies
_BLOCKED_AVAILABILITY = {
    "subscriber_only",
    "premium",
    "needs_premium",
    "needs_auth",
    "private",
    "unavailable",
}

_MEMBERS_TITLE_RE = re.compile(
    r"(\bmembers?\s*[-–—]?\s*only\b|\bmember(?:s)?\s+exclusive\b|\[members?\]|\(members?\s*only\))",
    re.I,
)
_PRIVATE_OR_DELETED_TITLE_RE = re.compile(
    r"^\[?\s*(private video|deleted video)\s*\]?$",
    re.I,
)


def _is_undownloadable(item: dict[str, Any]) -> bool:
    """True for members-only / premium / private entries we should hide."""
    availability = str(item.get("availability") or "").strip().lower()
    if availability in _BLOCKED_AVAILABILITY:
        return True
    title = str(item.get("title") or "")
    if _MEMBERS_TITLE_RE.search(title):
        return True
    if _PRIVATE_OR_DELETED_TITLE_RE.match(title.strip()):
        return True
    # Some flat dumps put badges in a list of strings / dicts
    badges = item.get("badges") or item.get("availability_badges") or []
    if isinstance(badges, list):
        blob = " ".join(str(b) for b in badges).lower()
        if "member" in blob or "premium" in blob or "subscriber" in blob:
            return True
    return False


def _entry_display_title(item: dict[str, Any], video_id: str) -> str:
    """Readable catalog title — never leave private stubs as Untitled."""
    raw = str(item.get("title") or item.get("fulltitle") or "").strip()
    availability = str(item.get("availability") or "").strip().lower()
    if _PRIVATE_OR_DELETED_TITLE_RE.match(raw) or availability == "private":
        return f"Private video [{video_id}]"
    if availability in {"unavailable"} or raw.lower() in {"[deleted video]", "deleted video"}:
        return f"Deleted video [{video_id}]"
    if raw and raw.lower() != "untitled":
        return raw
    return f"Unavailable video [{video_id}]"


@dataclass
class SourceInfo:
    title: str
    yt_id: str | None
    source_type: str
    folder_name: str
    thumbnail_url: str | None = None
    banner_url: str | None = None
    webpage_url: str | None = None
    description: str | None = None
    subscriber_count: int | None = None


def _ssl_env() -> dict[str, str]:
    """Subprocess env for yt-dlp.

    On Windows, leave CA paths alone so Python/OpenSSL use the **Windows
    certificate store** (includes VPN roots like Surfshark). Forcing certifi
    here breaks those. Linux/macOS can optionally use certifi if unset.
    """
    import os

    env = os.environ.copy()
    if sys.platform.startswith("win"):
        # Prefer system store — do not override with certifi
        return env
    try:
        import certifi

        ca = certifi.where()
        env.setdefault("SSL_CERT_FILE", ca)
        env.setdefault("REQUESTS_CA_BUNDLE", ca)
        env.setdefault("CURL_CA_BUNDLE", ca)
    except Exception:
        pass
    return env


def _ytdlp_cmd() -> list[str]:
    """Resolve how to invoke yt-dlp.

    Default (empty / "yt-dlp" / "yt_dlp"): prefer a managed ``tools/yt-dlp``
    binary (auto-updated), else the bundled pip module via ``-m yt_dlp``.
    Existing paths override for advanced setups.
    """
    cfg = get_config()
    configured = (cfg.ytdlp_path or "").strip()

    # Bundled / managed — default for portable installs
    if not configured or configured in {"yt-dlp", "yt_dlp"}:
        try:
            from .ytdlp_update import managed_ytdlp_path

            managed = managed_ytdlp_path()
            if managed.exists():
                return [str(managed)]
        except Exception:
            pass
        # Frozen: re-invoke this exe with -m yt_dlp (tray_app dispatches to yt-dlp).
        # Never pass a .py launcher path — PyInstaller would start another tray instance.
        if getattr(sys, "frozen", False):
            return [sys.executable, "-m", "yt_dlp"]
        if sys.platform.startswith("win"):
            launcher = Path(__file__).resolve().parents[2] / "ytdlp_launch.py"
            if launcher.exists():
                return [sys.executable, str(launcher)]
        return [sys.executable, "-m", "yt_dlp"]

    path = Path(configured)
    if path.exists():
        return [str(path)]

    found = _which(configured)
    if found:
        return [found]

    if " " in configured:
        return configured.split()

    return [configured]


def _bundled_ffmpeg() -> Path | None:
    """Prefer ffmpeg shipped inside the ytarr app folder."""
    from ..config import ROOT_DIR

    win = sys.platform.startswith("win")
    name = "ffmpeg.exe" if win else "ffmpeg"
    for rel in (
        Path("tools") / "ffmpeg" / name,
        Path("tools") / name,
        Path("bin") / "ffmpeg" / name,
        Path("bin") / name,
    ):
        candidate = ROOT_DIR / rel
        if candidate.exists():
            return candidate
    return None


def _ffmpeg_candidates() -> list[Path]:
    """Fallback locations outside the app (legacy / optional)."""
    home = Path.home()
    desktop = home / "Desktop"
    local = Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else None
    return [
        desktop / "ytdlp" / "ffmpeg.exe",
        desktop / "yt-dlp" / "ffmpeg.exe",
        *(
            [
                local / "Programs" / "yt-dlp" / "ffmpeg.exe",
            ]
            if local
            else []
        ),
    ]


def resolve_ffmpeg() -> Path | None:
    """Return path to ffmpeg binary, preferring the app's tools/ folder."""
    global _ffmpeg_resolved
    if _ffmpeg_resolved is not _FFMPEG_UNSET:
        return _ffmpeg_resolved  # type: ignore[return-value]

    cfg = get_config()
    configured = (cfg.ffmpeg_path or "").strip()
    found: Path | None = None
    if configured:
        p = Path(configured)
        if not p.is_absolute():
            from ..config import ROOT_DIR

            p = ROOT_DIR / p
        if p.is_dir():
            exe = p / ("ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg")
            if exe.exists():
                found = exe
        elif p.exists():
            found = p

    if found is None:
        bundled = _bundled_ffmpeg()
        if bundled:
            found = bundled

    if found is None:
        which = _which("ffmpeg")
        if which:
            found = Path(which)

    if found is None:
        for candidate in _ffmpeg_candidates():
            if candidate.exists():
                found = candidate
                break

    _ffmpeg_resolved = found
    return found


def _ffmpeg_available() -> bool:
    return resolve_ffmpeg() is not None


def _ffmpeg_location_args() -> list[str]:
    """Tell yt-dlp where ffmpeg lives (directory containing the binary)."""
    ffmpeg = resolve_ffmpeg()
    if not ffmpeg:
        return []
    # yt-dlp --ffmpeg-location accepts the binary or its directory
    return ["--ffmpeg-location", str(ffmpeg.parent if ffmpeg.name.lower().startswith("ffmpeg") else ffmpeg)]


def _js_runtime_args() -> list[str]:
    """YouTube extraction increasingly needs a JS runtime (Node or Deno)."""
    global _js_runtime_cached
    if _js_runtime_cached is not None:
        return list(_js_runtime_cached)
    if _which("node"):
        _js_runtime_cached = ["--js-runtimes", "node"]
    elif _which("deno"):
        _js_runtime_cached = ["--js-runtimes", "deno"]
    else:
        _js_runtime_cached = []
    return list(_js_runtime_cached)


def _resolve_format(format_selector: str) -> tuple[str, bool]:
    """Return (format, needs_merge).

    ``bv*+ba`` requires ffmpeg to merge. Without ffmpeg, fall back to a
    single progressive stream so downloads still succeed.
    """
    fmt = (format_selector or "bv*+ba/b").strip() or "bv*+ba/b"
    needs_merge = "+" in fmt
    if needs_merge and not _ffmpeg_available():
        return "b", False
    return fmt, needs_merge


def _subprocess_hide_kwargs() -> dict[str, Any]:
    """Keep yt-dlp/ffmpeg from flashing console windows on Windows tray builds."""
    if not sys.platform.startswith("win"):
        return {}
    # CREATE_NO_WINDOW (0x08000000) — no console for the child process
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return {"creationflags": flags}


_download_procs: dict[int, subprocess.Popen[str]] = {}
_killed_jobs: set[int] = set()
_download_proc_lock = threading.Lock()


def _kill_proc_tree(proc: subprocess.Popen[str]) -> None:
    pid = proc.pid
    if not pid:
        return
    try:
        if sys.platform.startswith("win"):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                check=False,
                capture_output=True,
                **_subprocess_hide_kwargs(),
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def kill_download_process(job_id: int) -> bool:
    """Stop an in-flight yt-dlp (+ ffmpeg) tree for this download job."""
    jid = int(job_id)
    with _download_proc_lock:
        _killed_jobs.add(jid)
        proc = _download_procs.pop(jid, None)
    if proc is None:
        return False
    _kill_proc_tree(proc)
    return True


def kill_all_download_processes() -> int:
    with _download_proc_lock:
        items = list(_download_procs.items())
        _download_procs.clear()
        for jid, _proc in items:
            _killed_jobs.add(jid)
    n = 0
    for _jid, proc in items:
        _kill_proc_tree(proc)
        n += 1
    return n


# Chrome/Edge on Windows: App-Bound encryption (yt-dlp#10927) or locked cookie DB
# while the browser is open (yt-dlp#7271). Prefer Netscape cookies.txt.
_BROWSER_COOKIES_GUIDANCE = (
    "Browser cookies blocked yt-dlp on Windows (Chrome/Edge locked DB or App-Bound "
    "encryption). Fix: export a Netscape cookies.txt (e.g. extension "
    "\"Get cookies.txt LOCALLY\" while signed into YouTube), set Settings → "
    "Download Clients → Cookies file to that path, and set Cookies from browser "
    "to Off. Alternatives: close Chrome/Edge completely, or use Firefox for "
    "cookies-from-browser. "
    "See https://github.com/yt-dlp/yt-dlp/issues/7271 and "
    "https://github.com/yt-dlp/yt-dlp/issues/10927"
)

_BROWSER_COOKIE_NAMES = frozenset(
    {"chrome", "edge", "firefox", "brave", "chromium", "opera", "vivaldi"}
)


def _is_browser_cookie_error(blob: str) -> bool:
    """True for DPAPI / App-Bound decrypt failures and locked cookie-DB copy errors."""
    b = (blob or "").lower()
    if not b:
        return False
    if "failed to decrypt with dpapi" in b or "decrypt with dpapi" in b:
        return True
    if "dpapi" in b and ("cookie" in b or "10927" in b):
        return True
    if "app-bound" in b or "app_bound" in b or "appbound" in b:
        return True
    if "could not copy" in b and "cookie" in b:
        return True
    if "7271" in b and "cookie" in b:
        return True
    return False


# Back-compat alias used by older call sites / tests
def _is_dpapi_cookie_error(blob: str) -> bool:
    return _is_browser_cookie_error(blob)


def _enrich_ytdlp_error(msg: str) -> str:
    """Replace cryptic yt-dlp cookie failures with actionable guidance."""
    text = (msg or "").strip()
    if not text:
        return text
    if _is_browser_cookie_error(text):
        return (
            "Failed to read browser cookies (locked DB / DPAPI / App-Bound). "
            + _BROWSER_COOKIES_GUIDANCE
        )
    low = text.lower()
    if any(
        s in low
        for s in ("age-restricted", "confirm your age", "inappropriate for some users")
    ):
        return (
            "Age-restricted — sign in required. "
            "Add a Netscape cookies.txt in Settings → Download Clients "
            "(prefer cookies.txt over Chrome/Edge on Windows), then Retry."
        )
    if any(
        s in low
        for s in (
            "live event will begin",
            "premiere will begin",
            "this live event",
            "is offline",
        )
    ):
        return (
            "Live event / premiere — cannot download yet. "
            "Ignore for now, or Retry after the stream finishes and YouTube has a normal video."
        )
    if "private video" in low:
        return (
            "Private video — cannot download. "
            "YouTube will not provide this file without owner access."
        )
    if "has been removed" in low or (
        "video unavailable" in low
        and any(s in low for s in ("removed", "deleted", "terminated", "private"))
    ):
        return (
            "Removed / unavailable on YouTube — cannot download. "
            "Safe to Ignore; this file will not process."
        )
    return text


def _ytdlp_failure_message(
    result: subprocess.CompletedProcess[str],
    fallback: str,
) -> str:
    raw = (result.stderr or result.stdout or fallback).strip() or fallback
    return _enrich_ytdlp_error(raw)


def _common_prefix_args(*, include_cookies: bool = True) -> list[str]:
    cfg = get_config()
    prefix: list[str] = []
    if cfg.nocheck_certificates:
        prefix.append("--no-check-certificates")
    # Prefer Netscape cookies.txt when the file exists — never combine with
    # --cookies-from-browser (Chrome/Edge DPAPI would still fail and confuse).
    if include_cookies:
        cookies_path = (cfg.ytdlp_cookies_path or "").strip()
        if cookies_path and Path(cookies_path).is_file():
            prefix.extend(["--cookies", cookies_path])
        else:
            browser = (cfg.ytdlp_cookies_from_browser or "").strip().lower()
            if browser in _BROWSER_COOKIE_NAMES:
                prefix.extend(["--cookies-from-browser", browser])
    prefix.extend(_js_runtime_args())
    prefix.extend(_ffmpeg_location_args())
    return prefix


_YTDLP_URL_HOSTS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
)


def _checked_ytdlp_url(url: str) -> str:
    """Validate a URL (or ytsearch query) passed to yt-dlp as a positional argument."""
    value = str(url or "").strip()
    if not value or value.startswith("-") or any(c in value for c in "\r\n\x00"):
        raise YtDlpError("Refusing to pass an invalid URL to yt-dlp.")
    if re.match(r"^ytsearch\d*:", value):
        return value
    try:
        parsed = urlparse(value)
    except ValueError as exc:
        raise YtDlpError("Refusing to pass an invalid URL to yt-dlp.") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or not host:
        raise YtDlpError("Refusing to pass a non-http(s) URL to yt-dlp.")
    if not any(host == h or host.endswith("." + h) for h in _YTDLP_URL_HOSTS):
        raise YtDlpError("Refusing to pass a non-YouTube URL to yt-dlp.")
    return value


def _guard_ytdlp_args(args: list[str]) -> list[str]:
    """Put "--" before the trailing URL so it can never be parsed as an option."""
    args = list(args or [])
    if not args or "--" in args:
        return args
    last = str(args[-1])
    if last == "--version":
        return args
    if last.startswith("-"):
        raise YtDlpError("Refusing to pass an argument that looks like an option to yt-dlp.")
    if ":" not in last:
        return args  # not a URL (e.g. a flag value); leave unchanged
    return [*args[:-1], "--", _checked_ytdlp_url(last)]


def _run(
    args: list[str],
    *,
    timeout: int | None = 120,
    capture: bool = True,
    include_cookies: bool = True,
    cookie_fallback: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run yt-dlp. On browser-cookie failures, optionally retry once without cookies
    so public channel/playlist catalog still loads while Chrome is open."""
    cmd = [*_ytdlp_cmd(), *_common_prefix_args(include_cookies=include_cookies), *_guard_ytdlp_args(args)]
    try:
        result = subprocess.run(
            cmd,
            check=False,
            capture_output=capture,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            env=_ssl_env(),
            **_subprocess_hide_kwargs(),
        )
    except FileNotFoundError as exc:
        raise YtDlpError(
            f"yt-dlp not found ({' '.join(_ytdlp_cmd())}). "
            "Install backend requirements (pip install -r backend/requirements.txt) "
            "or set an absolute ytdlp_path in settings."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise YtDlpError(f"yt-dlp timed out: {' '.join(cmd)}") from exc

    if (
        include_cookies
        and cookie_fallback
        and result.returncode != 0
        and _is_browser_cookie_error((result.stderr or "") + "\n" + (result.stdout or ""))
    ):
        try:
            from . import applog

            applog.log_error(
                "Browser cookies failed; retrying yt-dlp without cookies. "
                "Set a cookies.txt file or turn Cookies from browser Off. "
                + _BROWSER_COOKIES_GUIDANCE,
                source="ytdlp",
            )
        except Exception:
            pass
        return _run(
            args,
            timeout=timeout,
            capture=capture,
            include_cookies=False,
            cookie_fallback=False,
        )
    return result


# UI polls /dashboard every few seconds — do not spawn yt-dlp each time.
_VERSION_TTL_SEC = 600.0
_version_cache: tuple[float, tuple[bool, str | None, str | None]] | None = None


def invalidate_version_cache() -> None:
    global _version_cache
    _version_cache = None


def get_version(*, force: bool = False) -> tuple[bool, str | None, str | None]:
    global _version_cache
    now = time.monotonic()
    if (
        not force
        and _version_cache is not None
        and now - _version_cache[0] < _VERSION_TTL_SEC
    ):
        return _version_cache[1]
    try:
        # Skip cookies — --version must not fail on Chrome/Edge DPAPI
        result = _run(["--version"], timeout=30, include_cookies=False)
    except YtDlpError as exc:
        out = (False, None, str(exc))
        _version_cache = (now, out)
        return out
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "unknown error").strip()
        out = (False, None, err)
        _version_cache = (now, out)
        return out
    version = (result.stdout or "").strip().splitlines()[0] if result.stdout else None
    out = (True, version, None)
    _version_cache = (now, out)
    return out


def _safe_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:180] or "Unknown"


def _parse_upload_date(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value)
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(text.replace("+00:00", "Z"), fmt.replace("%z", "Z") if "Z" in text else fmt)
        except ValueError:
            continue
    try:
        ts = int(value)
        return datetime.utcfromtimestamp(ts)
    except (TypeError, ValueError, OSError):
        return None


def _pick_best_thumbnail(thumbnails: list[dict[str, Any]] | None) -> str | None:
    if not thumbnails:
        return None
    ranked = sorted(
        (t for t in thumbnails if t.get("url")),
        key=lambda t: (t.get("height") or 0) * (t.get("width") or 0),
        reverse=True,
    )
    return ranked[0]["url"] if ranked else None


def _pick_channel_poster(thumbnails: list[dict[str, Any]] | None) -> str | None:
    cands = _channel_poster_candidates(thumbnails)
    return cands[0] if cands else None


def _channel_poster_candidates(
    thumbnails: list[dict[str, Any]] | None,
    entries: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Ordered avatar / square / video-thumb URLs to try for a channel poster."""
    urls: list[str] = []
    seen: set[str] = set()

    def add(url: object) -> None:
        u = str(url or "").strip()
        if not u or u in seen:
            return
        seen.add(u)
        urls.append(u)

    usable = [t for t in (thumbnails or []) if t.get("url")]
    # Prefer already-sized square avatars (more reliable than avatar_uncropped =s0)
    squares = [
        t
        for t in usable
        if int(t.get("width") or 0) > 0
        and int(t.get("height") or 0) > 0
        and 0.8 <= (int(t["width"]) / int(t["height"])) <= 1.25
    ]
    for t in sorted(
        squares,
        key=lambda x: int(x.get("width") or 0) * int(x.get("height") or 0),
        reverse=True,
    ):
        add(t["url"])
    for t in usable:
        tid = str(t.get("id") or "").lower()
        if tid == "avatar_uncropped" or "avatar" in tid:
            add(t["url"])
    for t in usable:
        tid = str(t.get("id") or "").lower()
        if "banner" in tid:
            continue
        add(t["url"])

    for item in entries or []:
        add(item.get("thumbnail") or _pick_best_thumbnail(item.get("thumbnails")))
        vid = str(item.get("id") or "").strip()
        if vid and not vid.startswith("http") and len(vid) >= 6:
            add(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
            add(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg")

    return urls


def _normalize_yt_image_url(url: str) -> str:
    """yt3.googleusercontent.com bare / =s0 URLs often 400; request a concrete size."""
    u = (url or "").strip()
    if not u:
        return u
    host_ok = "googleusercontent.com" in u or "ytimg.com" in u
    if not host_ok:
        return u
    # Video thumbnails such as i.ytimg.com/vi/<id>/hqdefault.jpg break with a size suffix.
    if "ytimg.com" in u and ("/vi/" in u or "/vi_webp/" in u):
        return u
    if u.endswith("=s0"):
        return u[:-3] + "=s900-c-k-c0x00ffffff-no-rj"
    # Path segment with no size query (common for channel banners/avatars)
    leaf = u.rsplit("/", 1)[-1]
    if leaf and "=" not in leaf and "?" not in leaf:
        return u + "=s900-c-k-c0x00ffffff-no-rj"
    return u


def _looks_like_image(data: bytes) -> bool:
    if not data or len(data) < 12:
        return False
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def image_file_ok(path: Path) -> bool:
    """True if path exists and starts with a known image magic header."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as fh:
            return _looks_like_image(fh.read(16))
    except OSError:
        return False


def _image_ssl_context():
    """Reuse one SSL context across poster downloads."""
    global _ssl_ctx, _ssl_ctx_nocheck, _ssl_ctx_key
    import ssl

    cfg = get_config()
    nocheck = bool(cfg.nocheck_certificates)
    if _ssl_ctx_key is not None and _ssl_ctx_key == nocheck:
        return _ssl_ctx_nocheck if nocheck else _ssl_ctx

    if nocheck:
        _ssl_ctx_nocheck = ssl._create_unverified_context()
        _ssl_ctx_key = True
        return _ssl_ctx_nocheck

    ctx = ssl.create_default_context()
    if sys.platform.startswith("win"):
        try:
            import truststore

            ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:
            pass
    else:
        try:
            import certifi

            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            pass
    _ssl_ctx = ctx
    _ssl_ctx_key = False
    return ctx

def classify_url(url: str) -> str:
    """Return 'video', 'playlist', or 'channel' from a YouTube URL shape."""
    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()

    if "youtu.be" in host and path.strip("/"):
        return "video"
    if "watch" in path or "v=" in query or "/shorts/" in path or "/live/" in path:
        # playlist link that also has v= is still often a playlist intent if list= present
        if "list=" in query and "watch" in path:
            # Prefer playlist when list= is present unless user wants the single video —
            # callers decide mode; classification stays 'playlist' when list= dominates.
            return "playlist"
        return "video"
    if "playlist" in path or "list=" in query:
        return "playlist"
    if "/channel/" in path or "/@" in path or "/c/" in path or "/user/" in path:
        return "channel"
    return "channel"


def _guess_source_type(url: str, info: dict[str, Any]) -> str:
    url_kind = classify_url(url)
    # Handle URLs win over extractor quirks (@channel often comes back as youtube:tab playlist)
    if url_kind == "channel":
        return "channel"
    if url_kind == "video" and info.get("_type") in {None, "video"}:
        return "video"
    extractor = (info.get("extractor_key") or info.get("extractor") or "").lower()
    path = urlparse(url).path.lower()
    if url_kind == "playlist" or "playlist" in path or extractor.endswith("playlist"):
        return "playlist"
    if info.get("_type") == "playlist" and url_kind != "video":
        return "playlist"
    if info.get("_type") == "video":
        return "video"
    return url_kind


def resolve_source(url: str) -> SourceInfo:
    result = _run(
        [
            "--dump-single-json",
            "--flat-playlist",
            "--playlist-end",
            "1",
            "--no-download",
            url,
        ],
        timeout=180,
    )
    if result.returncode != 0:
        raise YtDlpError(_ytdlp_failure_message(result, "Failed to resolve source"))

    info = json.loads(result.stdout)
    source_type = _guess_source_type(url, info)

    if source_type == "video":
        title = str(info.get("title") or "Untitled")
        folder = _safe_folder_name(
            str(info.get("channel") or info.get("uploader") or "YouTube Videos")
        )
        yt_id = info.get("id")
        thumb = info.get("thumbnail") or _pick_best_thumbnail(info.get("thumbnails"))
    elif source_type == "playlist":
        # Keep playlist identity — do not collapse to the owning channel's id/title
        title = (
            info.get("playlist_title")
            or info.get("title")
            or info.get("channel")
            or info.get("uploader")
            or "Unknown"
        )
        yt_id = info.get("playlist_id") or info.get("id")
        folder = _safe_folder_name(str(title))
        thumb = info.get("thumbnail") or _pick_best_thumbnail(info.get("thumbnails"))
    else:
        title = (
            info.get("channel")
            or info.get("uploader")
            or info.get("playlist_title")
            or info.get("title")
            or "Unknown"
        )
        yt_id = (
            info.get("channel_id")
            or info.get("uploader_id")
            or info.get("id")
        )
        folder = _safe_folder_name(str(title))
        # Prefer avatar over banner — banner URLs from yt-dlp often fail to download
        thumb = _pick_channel_poster(info.get("thumbnails")) or info.get("thumbnail")

    banner = None
    thumbnails = info.get("thumbnails") or []
    for t in thumbnails:
        url_t = t.get("url") or ""
        tid = str(t.get("id") or "").lower()
        if "banner" in url_t or "banner" in tid:
            banner = url_t
            break

    desc_raw = info.get("description")
    description = str(desc_raw).strip() if desc_raw else ""
    if len(description) > 4000:
        description = description[:3999].rstrip() + "…"
    subs_raw = info.get("channel_follower_count") or info.get("subscriber_count")
    try:
        subscriber_count = int(subs_raw) if subs_raw is not None else None
    except (TypeError, ValueError):
        subscriber_count = None

    return SourceInfo(
        title=str(title),
        yt_id=str(yt_id) if yt_id else None,
        source_type=source_type,
        folder_name=folder,
        thumbnail_url=str(thumb) if thumb else None,
        banner_url=str(banner) if banner else None,
        webpage_url=info.get("webpage_url") or url,
        description=description,
        subscriber_count=subscriber_count,
    )


@dataclass
class SearchHit:
    kind: str  # channel | playlist | video
    title: str
    url: str
    id: str | None = None
    channel: str | None = None
    thumbnail_url: str | None = None
    duration: int | None = None
    description: str | None = None
    video_count: int | None = None


def search_youtube(
    query: str,
    *,
    kind: str = "channel",
    limit: int = 12,
    timeout: int = 90,
) -> list[SearchHit]:
    """Search YouTube via yt-dlp (Sonarr/TVDB-style lookup)."""
    q = query.strip()
    if not q:
        return []
    # Normalize common "Artist - Song" punctuation so ytsearch matches better
    q = re.sub(r"\s*[–—]\s*", " - ", q)
    q = re.sub(r"\s{2,}", " ", q).strip()
    kind = kind.strip().lower()
    if kind not in {"channel", "playlist", "video"}:
        raise YtDlpError("kind must be channel, playlist, or video")
    limit = max(1, min(int(limit), 25))

    # YouTube results filters (sp): channels / playlists / videos
    from urllib.parse import quote_plus

    encoded = quote_plus(q)
    if kind == "channel":
        search_url = f"https://www.youtube.com/results?search_query={encoded}&sp=EgIQAg%253D%253D"
    elif kind == "playlist":
        search_url = f"https://www.youtube.com/results?search_query={encoded}&sp=EgIQAw%253D%253D"
    else:
        # ytsearchN is more reliable for videos than the results page scrape
        search_url = f"ytsearch{limit}:{q}"

    args = ["--flat-playlist", "--dump-json", "--no-download", "--playlist-end", str(limit), search_url]
    result = _run(args, timeout=timeout)
    if result.returncode != 0:
        raise YtDlpError(_ytdlp_failure_message(result, "YouTube search failed"))

    hits: list[SearchHit] = []
    seen_ids: set[str] = set()
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("_type") == "playlist" and kind == "video":
            continue

        item_id = item.get("id") or item.get("url")
        title = str(item.get("title") or item.get("fulltitle") or "Untitled")
        channel = item.get("channel") or item.get("uploader") or item.get("playlist_channel")

        # Build a usable URL
        url = item.get("url") or item.get("webpage_url") or item.get("original_url")
        if not url and item_id:
            if kind == "channel" or item.get("_type") == "channel" or str(item_id).startswith("UC"):
                url = f"https://www.youtube.com/channel/{item_id}"
            elif kind == "playlist" or item.get("_type") == "playlist":
                url = f"https://www.youtube.com/playlist?list={item_id}"
            else:
                url = f"https://www.youtube.com/watch?v={item_id}"
        if not url:
            continue

        # Normalize relative youtube URLs
        if isinstance(url, str) and url.startswith("/"):
            url = "https://www.youtube.com" + url

        hit_kind = kind
        extractor = (item.get("extractor_key") or item.get("ie_key") or "").lower()
        if "channel" in extractor or str(item_id).startswith("UC"):
            hit_kind = "channel"
        elif "playlist" in extractor or (isinstance(item_id, str) and item_id.startswith("PL")):
            hit_kind = "playlist"
        elif kind == "video":
            hit_kind = "video"

        # Skip channel/playlist shells when the user asked for videos
        if kind == "video" and hit_kind != "video":
            continue

        dedupe_key = str(item_id or url)
        if dedupe_key in seen_ids:
            continue
        seen_ids.add(dedupe_key)

        video_count = None
        if hit_kind == "playlist":
            for field in ("playlist_count", "n_entries"):
                raw = item.get(field)
                if isinstance(raw, int):
                    video_count = raw
                    break

        # Prefer maxres / hq thumb for videos when flat-playlist only has tiny ones
        thumb = item.get("thumbnail") or _pick_best_thumbnail(item.get("thumbnails"))
        if not thumb and hit_kind == "video" and item_id and len(str(item_id)) == 11:
            thumb = f"https://i.ytimg.com/vi/{item_id}/hqdefault.jpg"

        hits.append(
            SearchHit(
                kind=hit_kind,
                title=title,
                url=str(url),
                id=str(item_id) if item_id else None,
                channel=str(channel) if channel else None,
                thumbnail_url=thumb,
                duration=int(item["duration"]) if item.get("duration") else None,
                description=(str(item.get("description"))[:240] if item.get("description") else None),
                video_count=video_count,
            )
        )
        if len(hits) >= limit:
            break
    return hits


def channel_topic_tags(channel_url: str, *, timeout: int = 45) -> list[str]:
    """Pull tags/categories from a channel (and a few recent uploads) via yt-dlp."""
    result = _run(
        [
            "--dump-single-json",
            "--flat-playlist",
            "--playlist-end",
            "8",
            "--no-download",
            channel_url,
        ],
        timeout=timeout,
    )
    if result.returncode != 0 or not result.stdout:
        err = (result.stderr or result.stdout or "").strip()
        if err and _is_dpapi_cookie_error(err):
            try:
                from . import applog

                applog.log_error(_enrich_ytdlp_error(err), source="ytdlp")
            except Exception:
                pass
        return []
    try:
        info = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []

    raw: list[str] = []
    for key in ("tags", "categories"):
        val = info.get(key)
        if isinstance(val, list):
            raw.extend(str(x) for x in val if x)
    for entry in info.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        for key in ("tags", "categories"):
            val = entry.get(key)
            if isinstance(val, list):
                raw.extend(str(x) for x in val if x)

    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = re.sub(r"\s+", " ", str(item).strip())
        if len(text) < 3 or len(text) > 48:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out[:12]


def _channel_playlists_url(channel_url: str) -> str:
    """Normalize a channel URL to its /playlists tab."""
    raw = channel_url.strip().rstrip("/")
    parsed = urlparse(raw)
    path = parsed.path or ""
    # Already on playlists
    if path.lower().endswith("/playlists"):
        return raw
    # Strip common tabs
    for suffix in ("/videos", "/streams", "/shorts", "/community", "/featured", "/about"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    if not path or path == "/":
        raise YtDlpError("Not a channel URL")
    return f"{parsed.scheme or 'https'}://{parsed.netloc}{path}/playlists"


def _ydl_fetch_html(url: str) -> str:
    """Fetch a YouTube page using yt-dlp's downloader (same SSL path as downloads)."""
    cfg = get_config()
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": bool(cfg.nocheck_certificates),
    }
    try:
        from yt_dlp.networking.common import Request
        from yt_dlp.YoutubeDL import YoutubeDL
    except ImportError as exc:
        raise YtDlpError("yt-dlp is not installed") from exc

    # Windows: trust OS/VPN roots (Surfshark, etc.)
    if sys.platform.startswith("win"):
        try:
            import truststore

            truststore.inject_into_ssl()
        except Exception:
            pass

    with YoutubeDL(opts) as ydl:
        resp = ydl.urlopen(Request(url, headers={"Accept-Language": "en-US,en"}))
        return resp.read().decode("utf-8", "replace")


def _parse_video_count_text(text: str) -> int | None:
    m = re.search(r"([\d,]+)\s+videos?", text, re.I)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _playlist_counts_from_channel_html(html: str) -> dict[str, int]:
    """Map playlist id -> video count from channel /playlists page badges."""
    m = re.search(r"ytInitialData\s*=\s*(\{.+?\})\s*;", html, re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return {}

    counts: dict[str, int] = {}

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            lv = obj.get("lockupViewModel")
            if isinstance(lv, dict) and lv.get("contentType") == "LOCKUP_CONTENT_TYPE_PLAYLIST":
                pid = lv.get("contentId")
                if not isinstance(pid, str):
                    blob = json.dumps(lv)
                    pm = re.search(r'"playlistId"\s*:\s*"(PL[^"]+)"', blob)
                    pid = pm.group(1) if pm else None
                if isinstance(pid, str):
                    cm = re.search(r'"text"\s*:\s*"(\d[\d,]*)\s+videos?"', json.dumps(lv))
                    if cm:
                        try:
                            counts[pid] = int(cm.group(1).replace(",", ""))
                        except ValueError:
                            pass
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(data)
    return counts


def _lookup_playlist_count(counts: dict[str, int], playlist_id: str | None) -> int | None:
    if not playlist_id or not counts:
        return None
    if playlist_id in counts:
        return counts[playlist_id]
    # Match truncated / prefix forms YouTube sometimes returns
    for key, value in counts.items():
        if key.startswith(playlist_id) or playlist_id.startswith(key):
            return value
    return None


def list_channel_playlists(channel_url: str, *, limit: int = 50) -> list[SearchHit]:
    """List playlists for a channel (Lidarr album-style drill-in)."""
    playlists_url = _channel_playlists_url(channel_url)
    limit = max(1, min(int(limit), 100))
    args = [
        "--flat-playlist",
        "--dump-json",
        "--no-download",
        "--playlist-end",
        str(limit),
        playlists_url,
    ]
    result = _run(args, timeout=90)
    if result.returncode != 0:
        raise YtDlpError(
            _ytdlp_failure_message(result, "Failed to list channel playlists")
        )

    # Optional badge counts — do not block the add UI if this scrape is slow.
    counts: dict[str, int] = {}
    try:
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(_ydl_fetch_html, playlists_url)
            html = fut.result(timeout=8)
            counts = _playlist_counts_from_channel_html(html)
    except Exception:
        counts = {}

    channel_name: str | None = None
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue

        channel_name = (
            channel_name
            or item.get("channel")
            or item.get("uploader")
            or item.get("playlist_uploader")
        )

        item_id = item.get("id") or item.get("url")
        title = str(item.get("title") or item.get("playlist_title") or "Untitled")
        # Skip the channel root / non-playlist entries
        itype = (item.get("_type") or "").lower()
        ie = (item.get("ie_key") or item.get("extractor_key") or "").lower()
        if itype == "url" and "playlist" not in ie and not str(item_id).startswith(("PL", "OL", "UU", "LL", "FL", "RD")):
            # Still allow if URL looks like playlist
            url_guess = item.get("url") or item.get("webpage_url") or ""
            if "list=" not in str(url_guess) and "/playlist" not in str(url_guess):
                continue

        url = item.get("url") or item.get("webpage_url")
        if not url and item_id:
            url = f"https://www.youtube.com/playlist?list={item_id}"
        if isinstance(url, str) and url.startswith("/"):
            url = "https://www.youtube.com" + url
        if not url:
            continue

        key = str(item_id or url)
        if key in seen:
            continue
        seen.add(key)

        pid = str(item_id) if item_id else None
        # Prefer channel-page badge counts; flat-playlist often reports page size, not length.
        video_count = _lookup_playlist_count(counts, pid)
        if video_count is None:
            for field in ("playlist_count", "n_entries"):
                raw = item.get(field)
                if isinstance(raw, int) and raw > 0:
                    video_count = raw
                    break
                if isinstance(raw, str):
                    parsed_count = _parse_video_count_text(raw)
                    if parsed_count is not None:
                        video_count = parsed_count
                        break

        hits.append(
            SearchHit(
                kind="playlist",
                title=title,
                url=str(url),
                id=pid,
                channel=str(channel_name) if channel_name else None,
                thumbnail_url=item.get("thumbnail") or _pick_best_thumbnail(item.get("thumbnails")),
                duration=None,
                description=None,
                video_count=video_count,
            )
        )
        if len(hits) >= limit:
            break
    return hits


def list_entries(
    url: str,
    *,
    limit: int | None = None,
    playlist_start: int | None = None,
    playlist_end: int | None = None,
) -> list[PlaylistEntry]:
    # --playlist-end must come before URL
    args = [
        "--flat-playlist",
        "--dump-json",
        "--no-download",
        # YouTube flat feeds omit exact upload_date; approximate from "3 months ago".
        # Never use `epoch` — that is extraction time (always "now").
        "--extractor-args",
        "youtubetab:approximate_date",
    ]
    start = playlist_start
    end = playlist_end
    if limit is not None and start is None and end is None:
        end = int(limit)
    if start is not None:
        args.extend(["--playlist-start", str(max(1, int(start)))])
    if end is not None:
        args.extend(["--playlist-end", str(max(1, int(end)))])
    args.append(url)

    timeout = 120 if (start is not None or end is not None) else 300
    if start is not None and end is not None:
        span = max(1, int(end) - int(start) + 1)
        timeout = max(120, min(480, 60 + span * 2))
    result = _run(args, timeout=timeout)
    if result.returncode != 0:
        raise YtDlpError(_ytdlp_failure_message(result, "Failed to list entries"))

    entries: list[PlaylistEntry] = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        vid = item.get("id") or item.get("url")
        if not vid:
            continue
        # Skip non-video playlist wrappers
        if item.get("_type") == "playlist":
            continue
        if _is_undownloadable(item):
            continue
        pi = item.get("playlist_index") or item.get("playlist_autonumber")
        try:
            playlist_index = int(pi) if pi is not None else None
        except (TypeError, ValueError):
            playlist_index = None
        desc_raw = item.get("description")
        description = str(desc_raw).strip() if desc_raw else None
        if description and len(description) > 8000:
            description = description[:7999].rstrip() + "…"
        entries.append(
            PlaylistEntry(
                video_id=str(vid),
                title=_entry_display_title(item, str(vid)),
                published_at=_parse_upload_date(
                    item.get("upload_date")
                    or item.get("release_date")
                    or item.get("timestamp")
                    or item.get("release_timestamp")
                ),
                duration=int(item["duration"]) if item.get("duration") else None,
                thumbnail_url=item.get("thumbnail") or _pick_best_thumbnail(item.get("thumbnails")),
                url=item.get("url") or item.get("webpage_url"),
                playlist_index=playlist_index,
                description=description,
            )
        )
    # Keep playlist order when yt-dlp provides indices; otherwise Uploads newest-first.
    if any(e.playlist_index for e in entries):
        entries.sort(key=lambda e: (e.playlist_index is None, e.playlist_index or 10**9))
    else:
        entries.sort(
            key=lambda e: e.published_at or datetime.min,
            reverse=True,
        )
    return entries


@dataclass
class VideoInfo:
    upload_date: datetime | None = None
    description: str | None = None
    title: str | None = None
    duration: int | None = None


def _video_info_from_dict(item: dict[str, Any]) -> VideoInfo:
    desc = item.get("description")
    text = str(desc).strip() if desc else None
    if text and len(text) > 8000:
        text = text[:7999].rstrip() + "…"
    duration = item.get("duration")
    return VideoInfo(
        upload_date=_parse_upload_date(item.get("upload_date") or item.get("release_date")),
        description=text or None,
        title=str(item["title"]) if item.get("title") else None,
        duration=int(duration) if isinstance(duration, (int, float)) and duration else None,
    )


def info_json_path(media: Path) -> Path:
    return media.parent / f"{media.stem}.info.json"


def read_info_json(media: Path, *, delete: bool = True) -> VideoInfo | None:
    """Parse and (by default) remove the ``--write-info-json`` sidecar for a download."""
    path = info_json_path(media)
    if not path.is_file():
        return None
    try:
        item = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        info = _video_info_from_dict(item) if isinstance(item, dict) else None
    except (OSError, json.JSONDecodeError):
        info = None
    if delete:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return info


def fetch_video_info(video_id: str) -> VideoInfo | None:
    """Exact upload date + description for one video (flat catalog lists omit both)."""
    vid = (video_id or "").strip()
    if not vid:
        return None
    args = [
        "--skip-download",
        "--no-playlist",
        "--dump-json",
        f"https://www.youtube.com/watch?v={vid}",
    ]
    try:
        result = _run(args, timeout=90)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    line = (result.stdout or "").strip().splitlines()
    if not line:
        return None
    try:
        item = json.loads(line[0])
    except json.JSONDecodeError:
        return None
    return _video_info_from_dict(item) if isinstance(item, dict) else None


def fetch_video_description(video_id: str) -> str | None:
    info = fetch_video_info(video_id)
    return info.description if info else None


def download_image(url: str, dest: Path) -> Path | None:
    try:
        from urllib.request import Request, urlopen as _urlopen

        dest.parent.mkdir(parents=True, exist_ok=True)
        url = _normalize_yt_image_url(url)
        ctx = _image_ssl_context()
        req = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": "https://www.youtube.com/",
            },
        )
        with _urlopen(req, timeout=60, context=ctx) as resp:  # noqa: S310
            data = resp.read()
        if len(data) < 64 or not _looks_like_image(data):
            return None
        dest.write_bytes(data)
        return dest
    except Exception:
        return None


def fetch_channel_artwork(
    url: str,
    folder: Path,
) -> tuple[Path | None, Path | None]:
    """Write poster.jpg / fanart.jpg into folder using one primary yt-dlp dump."""
    folder.mkdir(parents=True, exist_ok=True)
    poster = folder / "poster.jpg"
    fanart = folder / "fanart.jpg"

    thumbs: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    banner_url: str | None = None
    try:
        result = _run(
            ["--dump-single-json", "--flat-playlist", "--playlist-end", "5", "--no-download", url],
            timeout=120,
        )
        if result.returncode == 0 and result.stdout:
            rich = json.loads(result.stdout)
            thumbs = list(rich.get("thumbnails") or [])
            entries = [e for e in (rich.get("entries") or []) if isinstance(e, dict)]
            for t in thumbs:
                u = t.get("url") or ""
                tid = str(t.get("id") or "").lower()
                if "banner" in u or "banner" in tid:
                    banner_url = u
                    break
            seed = _pick_channel_poster(thumbs) or rich.get("thumbnail")
            candidates = _channel_poster_candidates(thumbs, entries)
            if seed:
                candidates = [str(seed)] + [u for u in candidates if u != str(seed)]
        else:
            candidates = []
    except Exception:
        candidates = []

    poster_path = None
    for cand in candidates:
        poster_path = download_image(cand, poster)
        if poster_path:
            break

    # Rare fallback dump when flat listing had no usable avatar
    if not poster_path:
        try:
            result = _run(
                ["--dump-single-json", "--playlist-items", "0", "--no-download", url],
                timeout=120,
            )
            if result.returncode == 0 and result.stdout:
                rich2 = json.loads(result.stdout)
                for cand in _channel_poster_candidates(rich2.get("thumbnails"), rich2.get("entries")):
                    if cand in candidates:
                        continue
                    poster_path = download_image(cand, poster)
                    if poster_path:
                        break
                if not banner_url:
                    for t in rich2.get("thumbnails") or []:
                        u = t.get("url") or ""
                        tid = str(t.get("id") or "").lower()
                        if "banner" in u or "banner" in tid:
                            banner_url = u
                            break
        except Exception:
            pass

    fanart_path = None
    if banner_url:
        fanart_path = download_image(str(banner_url), fanart)

    return poster_path, fanart_path


_SPONSORBLOCK_ALLOWED = frozenset(
    {
        "sponsor",
        "intro",
        "outro",
        "selfpromo",
        "preview",
        "filler",
        "interaction",
        "music_offtopic",
        "hook",
        "all",
        "default",
    }
)


def _normalize_sponsorblock_categories(raw: str | None) -> str | None:
    """Return a sanitized comma list, or None when empty/disabled."""
    if not raw or not str(raw).strip():
        return None
    parts: list[str] = []
    for token in str(raw).replace(" ", "").split(","):
        if not token:
            continue
        # Allow yt-dlp exclusion syntax: -filler
        key = token[1:] if token.startswith("-") else token
        if key.lower() not in _SPONSORBLOCK_ALLOWED:
            continue
        parts.append(token.lower() if not token.startswith("-") else f"-{key.lower()}")
    return ",".join(parts) if parts else None


# Logged-in yt-dlp defaults include web_embedded (and sometimes web). As of late 2026
# those format URLs 403 unless a PO-token plugin is running. android/ios/mweb are worse:
# they require a GVS PO token, and android/ios ignore account cookies. Keep yt-dlp's
# maintained client list and drop only the broken one; tv_samsung is the last resort.
_YT_PLAYER_CLIENTS = "default,-web_embedded"
_YT_PLAYER_CLIENTS_FALLBACK = "tv_samsung"


_INCOMPLETE_MEDIA_STEM = re.compile(r"\.(?:f\d+|temp|part)$", re.IGNORECASE)
_PRINTABLE_MEDIA_EXTS = {".mkv", ".mp4", ".webm", ".m4a", ".mp3", ".opus", ".flac"}


def _printed_media_path(line: str) -> Path | None:
    """A finished media path printed by yt-dlp, not a merge fragment."""
    text = line.strip()
    merged = re.search(r'Merging formats into "(.+?)"', text)
    if merged:
        text = merged.group(1).strip()
    elif "Destination:" in text:
        text = text.split("Destination:", 1)[1].strip().strip('"')
    elif text.startswith("["):
        return None
    if not text or ("/" not in text and "\\" not in text):
        return None
    try:
        candidate = Path(text)
    except (OSError, ValueError):
        return None
    if candidate.suffix.lower() not in _PRINTABLE_MEDIA_EXTS:
        return None
    if _INCOMPLETE_MEDIA_STEM.search(candidate.stem):
        return None
    return candidate


def _subtitle_only_failure(lines: list[str]) -> bool:
    """True when every ERROR line is a subtitle fetch (often HTTP 429)."""
    errors = [ln for ln in lines if "ERROR:" in ln]
    if not errors:
        return False
    return all("subtitle" in ln.lower() for ln in errors)


# yt-dlp downloads subtitles before the video. A 429 there aborts with an empty
# folder, and retrying with subtitles still on just 429s again. After one hit,
# skip subtitles for a while so a failed batch can drain.
_SUBTITLE_COOLDOWN_SEC = 20 * 60
_subtitle_pause_until = 0.0
_subtitle_pause_lock = threading.Lock()


def _subs_paused() -> bool:
    return time.monotonic() < _subtitle_pause_until


def _pause_subtitles() -> None:
    global _subtitle_pause_until
    with _subtitle_pause_lock:
        now = time.monotonic()
        if now < _subtitle_pause_until:
            _subtitle_pause_until = now + _SUBTITLE_COOLDOWN_SEC
            return
        _subtitle_pause_until = now + _SUBTITLE_COOLDOWN_SEC
        fresh = True
    if not fresh:
        return
    try:
        from . import applog

        applog.log_warning(
            "YouTube returned HTTP 429 for subtitles. "
            "Videos will download without subtitles for 20 minutes, then subtitles will be tried again.",
            source="ytdlp",
        )
    except Exception:
        pass


def _is_player_client_retryable(blob: str) -> bool:
    b = blob.lower()
    needles = (
        "http error 403",
        "403:",
        "403 forbidden",
        "sign in to confirm",
        "confirm you're not a bot",
        "confirm you are not a bot",
        "bot check",
        "only images are available",
        "requested format is not available",
        "format is not available",
        "this content isn't available",
        "unable to download api page",
    )
    return any(n in b for n in needles)


def _incoming_dir(library_root: Path, video_id: str) -> Path:
    """Short per-video folder. Titles are not in the filename, so Windows cannot
    trim the id off the end, and the finished file is always in a known place."""
    from .incoming import ensure_incoming

    safe = re.sub(r"[^A-Za-z0-9_-]", "_", (video_id or "").strip())[:64] or "video"
    root = ensure_incoming(library_root)
    dest = root / safe
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _discard_fragments(folder: Path, *, keep: Path) -> None:
    from .rename import is_complete_media_file, is_media_file

    try:
        children = list(folder.iterdir())
    except OSError:
        return
    for path in children:
        if not path.is_file() or path.resolve() == keep.resolve():
            continue
        if path.name.startswith(keep.stem + ".") and not is_media_file(path):
            continue
        if is_media_file(path) and not is_complete_media_file(path):
            try:
                path.unlink()
            except OSError:
                pass


def _merge_fragments(folder: Path) -> Path | None:
    """ffmpeg-copy a leftover video+audio pair when yt-dlp deleted the merged name."""
    from .rename import is_media_file

    try:
        children = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return None
    frags = [p for p in children if is_media_file(p) and _INCOMPLETE_MEDIA_STEM.search(p.stem)]
    if len(frags) < 2:
        return None
    audio_exts = {".m4a", ".mp3", ".opus", ".ogg", ".wav", ".aac"}
    audioish = [p for p in frags if p.suffix.lower() in audio_exts]
    videoish = [p for p in frags if p not in audioish]
    if not videoish:
        return None
    videoish.sort(key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)
    video = videoish[0]
    if audioish:
        audio = max(audioish, key=lambda p: p.stat().st_size if p.exists() else 0)
    elif len(videoish) >= 2:
        audio = videoish[1]
    else:
        return None
    ffmpeg = resolve_ffmpeg()
    if ffmpeg is None:
        return None
    base = _INCOMPLETE_MEDIA_STEM.sub("", video.stem) or video.stem
    out = folder / f"{base}.mkv"
    proc = subprocess.run(
        [
            str(ffmpeg),
            "-y",
            "-i",
            str(video),
            "-i",
            str(audio),
            "-c",
            "copy",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            str(out),
        ],
        check=False,
        capture_output=True,
        **_subprocess_hide_kwargs(),
    )
    if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
        return out
    try:
        if out.exists():
            out.unlink()
    except OSError:
        pass
    return None


def _pick_finished_media(folder: Path) -> Path | None:
    from .rename import is_complete_media_file, is_media_file

    try:
        children = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return None
    complete = [p for p in children if is_complete_media_file(p)]
    if complete:
        complete.sort(key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)
        return complete[0]
    temps = [
        p
        for p in children
        if is_media_file(p)
        and (p.stem.lower().endswith(".temp") or p.stem.lower().endswith(".uncut"))
    ]
    if temps:
        temps.sort(key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)
        best = temps[0]
        stem = re.sub(r"\.(?:temp|uncut)$", "", best.stem, flags=re.IGNORECASE)
        target = best.with_name(stem + best.suffix)
        try:
            if target.exists():
                target.unlink()
            best.rename(target)
            return target
        except OSError:
            return best if best.exists() else None
    return _merge_fragments(folder)


def _adopt_download(staging: Path | None, printed: Path | None) -> Path | None:
    """Use the real file on disk, not the path yt-dlp printed before deleting a fragment."""
    from .rename import is_complete_media_file

    candidates: list[Path] = []
    if printed is not None:
        candidates.append(printed)
        if printed.suffix:
            for ext in (".mkv", ".mp4", ".webm", ".m4a", ".flac"):
                alt = printed.with_suffix(ext)
                if alt not in candidates:
                    candidates.append(alt)
    for path in candidates:
        try:
            if path.exists() and is_complete_media_file(path):
                _discard_fragments(path.parent, keep=path)
                return path
        except OSError:
            continue
    if staging is None or not staging.exists():
        return None
    picked = _pick_finished_media(staging)
    if picked is not None:
        _discard_fragments(staging, keep=picked)
    return picked


def _staging_note(folder: Path | None) -> str:
    if folder is None:
        return "no staging folder"
    try:
        children = [p for p in folder.iterdir() if p.is_file()]
    except OSError as exc:
        return f"could not list {folder}: {exc}"
    if not children:
        return f"{folder} is empty"
    bits = []
    for path in children[:12]:
        try:
            size = path.stat().st_size
        except OSError:
            size = -1
        bits.append(f"{path.name} ({size} bytes)")
    extra = f" +{len(children) - 12} more" if len(children) > 12 else ""
    return f"{folder}: " + ", ".join(bits) + extra


def _clear_partials(folder: Path) -> None:
    """Drop resume leftovers. Keep any real media so a retry cannot erase it."""
    try:
        children = list(folder.iterdir())
    except OSError:
        return
    for path in children:
        name = path.name.lower()
        if not path.is_file():
            continue
        if name.endswith(".part") or name.endswith(".ytdl"):
            try:
                path.unlink()
            except OSError:
                pass


def download_video(
    video_url: str,
    *,
    library_root: Path,
    output_template: str,
    format_selector: str,
    progress_cb: Callable[[float], None] | None = None,
    extract_audio: bool = False,
    audio_format: str = "m4a",
    sponsorblock_categories: str | None = None,
    job_id: int | None = None,
    video_codec: str | None = None,
    container: str | None = None,
    embed_metadata: bool = True,
    embed_chapters: bool = True,
    write_thumbnail: bool = False,
    write_subtitles: bool = False,
    subtitle_langs: str = "en.*",
    auto_subtitles: bool = False,
    sponsorblock_mark_categories: str | None = None,
    video_id: str | None = None,
) -> Path | None:
    """Download one video. Writes ``<name>.info.json`` beside the media (see read_info_json)."""
    from . import quality as quality_svc

    library_root.mkdir(parents=True, exist_ok=True)
    # Stage as "<id>.<ext>" in a private folder. The old template put a long title
    # in the filename, yt-dlp then printed a merge fragment and deleted it, and the
    # finished file was easy to miss. Organize still applies the Plex name afterwards.
    staging: Path | None = None
    if (video_id or "").strip():
        staging = _incoming_dir(library_root, video_id.strip())
        outtmpl = staging.as_posix() + "/%(id)s.%(ext)s"
    else:
        outtmpl = str(library_root).rstrip("\\/") + "/" + output_template.lstrip("/\\")
    sb_cats = _normalize_sponsorblock_categories(sponsorblock_categories)
    if extract_audio and not _ffmpeg_available():
        raise YtDlpError(
            "ffmpeg is required for Music (audio) downloads. "
            "Install tools/ffmpeg (scripts\\fetch-ffmpeg.ps1) or set ffmpeg_path in Settings."
        )
    if sb_cats and not _ffmpeg_available():
        raise YtDlpError(
            "ffmpeg is required to cut SponsorBlock segments. "
            "Install tools/ffmpeg or disable SponsorBlock remove in Settings."
        )
    sb_mark = None if sb_cats else _normalize_sponsorblock_categories(sponsorblock_mark_categories)
    merge_container = quality_svc.resolve_container(container, video_codec)
    codec_sort: str | None = None
    if not extract_audio:
        codec_sort = quality_svc.video_codec_sort(video_codec)
        if merge_container == "mp4" and codec_sort and "acodec" not in codec_sort:
            codec_sort += ",acodec:m4a"
    fmt, needs_merge = _resolve_format(format_selector)
    have_ffmpeg = _ffmpeg_available()

    subtitle_blocked = False

    def _build_args(
        *,
        player_clients: str | None = None,
        include_cookies: bool = True,
        skip_subs: bool = False,
    ) -> list[str]:
        args = [
            *_common_prefix_args(include_cookies=include_cookies),
            "--newline",
            "--retries",
            "10",
            "--fragment-retries",
            "10",
            "--retry-sleep",
            "http:2",
            "--retry-sleep",
            "fragment:2",
            "--sleep-requests",
            "1",
            "-f",
            fmt,
            "-o",
            outtmpl,
            "--force-overwrites",
            # --print implies simulate unless a later stage or --no-simulate is set.
            # Simulate exits 0 and writes nothing, which showed up as "no media file".
            "--no-simulate",
            "--print",
            "after_move:filepath",
            "--write-info-json",
        ]
        clients = player_clients or _YT_PLAYER_CLIENTS
        args.extend(["--extractor-args", f"youtube:player_client={clients}"])
        if sys.platform.startswith("win"):
            args[0:0] = ["--windows-filenames"]
        if extract_audio:
            afmt = audio_format if audio_format in {"flac", "m4a"} else "m4a"
            # AAC→m4a is a stream copy; anything else is decoded once (FLAC) or, for a
            # non-AAC fallback in m4a mode, encoded at the best VBR setting.
            args.extend(["-x", "--audio-format", afmt, "--audio-quality", "0"])
            # Cover art for Plex Music
            args.extend(["--embed-thumbnail", "--convert-thumbnails", "jpg"])
        else:
            if codec_sort:
                args.extend(["-S", codec_sort])
            if needs_merge:
                args.extend(["--merge-output-format", merge_container])
            if embed_metadata and have_ffmpeg:
                args.append("--embed-metadata")
            if embed_chapters and have_ffmpeg:
                args.append("--embed-chapters")
            if write_thumbnail:
                args.append("--write-thumbnail")
                if have_ffmpeg:
                    args.extend(["--convert-thumbnails", "jpg"])
            if write_subtitles and not skip_subs and not _subs_paused():
                langs = (subtitle_langs or "en.*").strip() or "en.*"
                # Subtitles are fetched before the video. A 429 used to abort the
                # job with an empty folder; the caller retries once without them.
                args.extend(["--write-subs", "--sub-langs", langs, "--sleep-subtitles", "5"])
                if auto_subtitles:
                    args.append("--write-auto-subs")
                if have_ffmpeg:
                    args.extend(["--convert-subs", "srt"])
        if sb_cats:
            args.extend(["--sponsorblock-remove", sb_cats])
        elif sb_mark and have_ffmpeg:
            args.extend(["--sponsorblock-mark", sb_mark])
        # "--" stops yt-dlp treating a URL that starts with "-" as an option.
        args.extend(["--", _checked_ytdlp_url(video_url)])
        return args

    def _run_once(args: list[str]) -> Path | None:
        cmd = [*_ytdlp_cmd(), *args]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_ssl_env(),
                **_subprocess_hide_kwargs(),
            )
        except FileNotFoundError as exc:
            raise YtDlpError(f"yt-dlp not found ({' '.join(_ytdlp_cmd())})") from exc

        if job_id is not None:
            with _download_proc_lock:
                _download_procs[int(job_id)] = proc

        nonlocal last_tail, subtitle_blocked
        file_path: Path | None = None
        existing_path: Path | None = None
        tail: list[str] = []
        error_lines: list[str] = []
        code = -1
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    tail.append(line)
                    if len(tail) > 40:
                        tail = tail[-40:]
                    if "ERROR:" in line:
                        error_lines.append(line)
                match = PROGRESS_RE.search(line)
                if match and progress_cb:
                    try:
                        progress_cb(float(match.group("pct")))
                    except ValueError:
                        pass
                candidate = _printed_media_path(line)
                if candidate is not None:
                    file_path = candidate
                    if candidate.exists():
                        existing_path = candidate

            code = proc.wait()
            last_tail = list(tail)
        except Exception:
            _kill_proc_tree(proc)
            raise
        finally:
            if job_id is not None:
                with _download_proc_lock:
                    current = _download_procs.get(int(job_id))
                    if current is proc:
                        _download_procs.pop(int(job_id), None)

        if job_id is not None:
            with _download_proc_lock:
                cancelled = int(job_id) in _killed_jobs
                _killed_jobs.discard(int(job_id))
            if cancelled:
                raise YtDlpError("Cancelled")

        if existing_path is not None:
            file_path = existing_path

        if code != 0 and _subtitle_only_failure(error_lines):
            # Subtitles are requested before the video file exists. Keep a file if
            # one was already written; otherwise the caller retries with subs off.
            _pause_subtitles()
            subtitle_blocked = True
            if file_path is not None and file_path.exists():
                return file_path
            return None

        if code != 0:
            err_lines = [
                ln
                for ln in tail
                if ln.startswith("ERROR:")
                or "ERROR:" in ln
                or ln.startswith("WARNING:")
                or "ffmpeg" in ln.lower()
            ]
            detail = (
                " | ".join(err_lines[-4:])
                if err_lines
                else (" | ".join(tail[-6:]) if tail else "no output")
            )
            hint = ""
            blob = " ".join(tail).lower()
            if _is_dpapi_cookie_error(blob):
                raise YtDlpError(_enrich_ytdlp_error(detail or blob))
            if "ffmpeg" in blob and not _ffmpeg_available():
                hint = (
                    " Install ffmpeg and ensure it is on PATH for best quality "
                    "(bv*+ba merges), or keep using single-file format fallback."
                )
            if "unavailable" in blob or "private video" in blob:
                hint += " This video may be private, region-locked, or removed."
            if _is_player_client_retryable(blob):
                cfg = get_config()
                cookies_path = (cfg.ytdlp_cookies_path or "").strip()
                cookies_ok = bool(cookies_path and Path(cookies_path).is_file())
                if not cookies_ok and not (cfg.ytdlp_cookies_from_browser or "").strip():
                    hint += (
                        " YouTube may be blocking downloads — set cookies in "
                        "Settings → Download Clients (prefer cookies.txt over "
                        "Chrome/Edge cookies-from-browser on Windows)."
                    )
                if not _js_runtime_args():
                    hint += (
                        " No Node.js or Deno is on PATH — YouTube format extraction "
                        "403s without a JavaScript runtime. Install one and restart ytarr."
                    )
                hint += (
                    " Also run System → Updates so yt-dlp is current, then Retry."
                )
            raise YtDlpError(
                _enrich_ytdlp_error(f"yt-dlp failed (exit {code}): {detail}.{hint}".strip())
            )
        return file_path

    last_tail: list[str] = []

    def _attempt(*, include_cookies: bool = True, skip_subs: bool = False) -> Path | None:
        try:
            return _run_once(_build_args(include_cookies=include_cookies, skip_subs=skip_subs))
        except YtDlpError as exc:
            if str(exc).strip() == "Cancelled":
                raise
            if _is_browser_cookie_error(str(exc)):
                try:
                    from . import applog

                    applog.log_error(
                        "Browser cookies failed on download; retrying without cookies. "
                        + _BROWSER_COOKIES_GUIDANCE,
                        source="ytdlp",
                    )
                except Exception:
                    pass
                return _run_once(_build_args(include_cookies=False, skip_subs=skip_subs))
            if not _is_player_client_retryable(str(exc)):
                raise
            # Drop the PO-token clients. android/ios/mweb 403 the same way.
            return _run_once(
                _build_args(
                    player_clients=_YT_PLAYER_CLIENTS_FALLBACK,
                    include_cookies=include_cookies,
                    skip_subs=skip_subs,
                )
            )

    def _return_found(printed: Path | None) -> Path | None:
        found = _adopt_download(staging, printed)
        if found is not None and progress_cb:
            progress_cb(100.0)
        return found

    def _once(skip_subs: bool) -> Path | None:
        try:
            printed = _attempt(skip_subs=skip_subs)
        except YtDlpError as exc:
            if str(exc).strip() == "Cancelled":
                raise
            found = _adopt_download(staging, None)
            if found is not None:
                if progress_cb:
                    progress_cb(100.0)
                return found
            raise
        return _return_found(printed)

    skip_subs = _subs_paused()
    found = _once(skip_subs)
    if found is not None:
        return found
    # A subtitle 429 happens before the video is written. Fetch the video once
    # without subtitles instead of repeating the same 429.
    if subtitle_blocked and not skip_subs:
        skip_subs = True
        found = _once(True)
        if found is not None:
            return found
    # A leftover .part/.ytdl can make yt-dlp skip the download and exit 0.
    if staging is not None:
        _clear_partials(staging)
        found = _once(skip_subs)
        if found is not None:
            return found
    detail = " | ".join(last_tail[-8:]) or "yt-dlp produced no output"
    raise YtDlpError(
        "Download finished but no media file was found on disk. "
        f"{_staging_note(staging)}. yt-dlp: {detail}"
    )


def video_page_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"
