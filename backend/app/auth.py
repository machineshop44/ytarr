"""Sonarr-style authentication: API key + optional Forms (username/password)."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
import sqlite3
import threading
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .config import get_config

SESSION_COOKIE = "ytarr_session"
SESSION_DAYS = 14

# Paths under /api that stay open (health / login / hub probes)
_PUBLIC_API_SUFFIXES = (
    "/api/ping",
    "/api/health",
    "/api/login",
    "/api/auth/status",
)

# ---------------------------------------------------------------------------
# Client IP (X-Forwarded-For honored ONLY from configured trusted proxies)
# ---------------------------------------------------------------------------
def _trusted_networks(cfg=None) -> list:
    cfg = cfg or get_config()
    nets = []
    for raw in getattr(cfg, "trusted_proxies", None) or []:
        try:
            nets.append(ipaddress.ip_network(str(raw).strip(), strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted(ip: str, nets: list) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in nets)


def client_ip(request: Request, cfg=None) -> str:
    """Real client address. Walks X-Forwarded-For right-to-left past trusted proxies.

    A forged header from an untrusted peer is ignored, so attackers cannot pick
    their own lockout bucket, and a proxy on the same PC no longer collapses every
    client into 127.0.0.1.
    """
    peer = (request.client.host if request.client else "") or "unknown"
    nets = _trusted_networks(cfg)
    if not nets or not _is_trusted(peer, nets):
        return peer
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    for hop in reversed(hops):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            return peer
        if not _is_trusted(hop, nets):
            return hop
    return hops[0] if hops else peer


# ---------------------------------------------------------------------------
# Persisted login lockout with exponential backoff (survives restarts)
# ---------------------------------------------------------------------------
_FREE_FAILS = 5            # failures allowed before the first lock
_BASE_LOCK_SEC = 30.0      # first lock; doubles each further failure
_MAX_LOCK_SEC = 3600.0
_FORGET_AFTER_SEC = 6 * 3600.0
_LOCK_GUARD = threading.Lock()
_MEM_FAILS: dict[str, tuple[int, float, float]] = {}  # key -> (fails, last, locked_until)


def login_key(ip: str, username: str) -> str:
    return f"{ip}|{(username or '').strip().lower()}"


def _lock_db() -> sqlite3.Connection | None:
    try:
        path = Path(get_config().data_dir) / "auth-lockout.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS login_failures ("
            "key TEXT PRIMARY KEY, fails INTEGER NOT NULL, last REAL NOT NULL, locked_until REAL NOT NULL)"
        )
        return conn
    except (sqlite3.Error, OSError):
        return None


def _load_failure(key: str) -> tuple[int, float, float]:
    conn = _lock_db()
    if conn is None:
        return _MEM_FAILS.get(key, (0, 0.0, 0.0))
    try:
        row = conn.execute(
            "SELECT fails, last, locked_until FROM login_failures WHERE key=?", (key,)
        ).fetchone()
        return (int(row[0]), float(row[1]), float(row[2])) if row else (0, 0.0, 0.0)
    except sqlite3.Error:
        return _MEM_FAILS.get(key, (0, 0.0, 0.0))
    finally:
        conn.close()


def _store_failure(key: str, fails: int, last: float, locked_until: float) -> None:
    conn = _lock_db()
    if conn is None:
        _MEM_FAILS[key] = (fails, last, locked_until)
        return
    try:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO login_failures(key, fails, last, locked_until) VALUES (?,?,?,?)",
                (key, fails, last, locked_until),
            )
    except sqlite3.Error:
        _MEM_FAILS[key] = (fails, last, locked_until)
    finally:
        conn.close()


def _clear_failure(key: str) -> None:
    _MEM_FAILS.pop(key, None)
    conn = _lock_db()
    if conn is None:
        return
    try:
        with conn:
            conn.execute("DELETE FROM login_failures WHERE key=?", (key,))
    except sqlite3.Error:
        pass
    finally:
        conn.close()


def login_retry_after(client_key: str) -> int:
    """Seconds until another attempt is allowed (0 = allowed now)."""
    with _LOCK_GUARD:
        _fails, _last, locked_until = _load_failure(client_key)
    remaining = locked_until - time.time()
    return int(remaining) + 1 if remaining > 0 else 0


def login_is_locked(client_key: str) -> bool:
    return login_retry_after(client_key) > 0


def record_login_failure(client_key: str) -> None:
    now = time.time()
    with _LOCK_GUARD:
        fails, last, _locked = _load_failure(client_key)
        if last and now - last > _FORGET_AFTER_SEC:
            fails = 0
        fails += 1
        locked_until = 0.0
        if fails >= _FREE_FAILS:
            locked_until = now + min(_MAX_LOCK_SEC, _BASE_LOCK_SEC * (2 ** (fails - _FREE_FAILS)))
        _store_failure(client_key, fails, now, locked_until)
    if locked_until:
        try:
            from .services import applog

            applog.log_warning(
                f"Login locked for {int(locked_until - now)}s after {fails} failed attempts",
                source="auth",
            )
        except Exception:  # noqa: BLE001
            pass


def record_login_success(client_key: str) -> None:
    with _LOCK_GUARD:
        _clear_failure(client_key)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    rounds = 200_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return f"pbkdf2_sha256${rounds}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    stored = (stored or "").strip()
    if not stored or not password:
        return False
    try:
        algo, rounds_s, salt_hex, hash_hex = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        rounds = int(rounds_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


_SECRET_CACHE: dict[str, bytes] = {}


def _session_secret() -> bytes:
    """Random signing secret persisted in data_dir, independent of the API key.

    A leaked or rotated API key no longer lets anyone forge (or invalidates) sessions.
    """
    path = Path(get_config().data_dir) / "session.secret"
    cached = _SECRET_CACHE.get(str(path))
    if cached:
        return cached
    secret: bytes | None = None
    try:
        if path.is_file():
            raw = bytes.fromhex(path.read_text(encoding="ascii").strip())
            if len(raw) >= 32:
                secret = raw
    except (OSError, ValueError):
        secret = None
    if secret is None:
        secret = secrets.token_bytes(32)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(secret.hex(), encoding="ascii")
            from .services.path_policy import restrict_to_owner

            restrict_to_owner(path)
        except OSError:
            pass  # in-memory only: sessions end on restart, still not forgeable
    _SECRET_CACHE[str(path)] = secret
    return secret


def create_session_token(username: str) -> str:
    exp = int(time.time()) + SESSION_DAYS * 86400
    payload = f"{username}|{exp}".encode("utf-8")
    sig = hmac.new(_session_secret(), payload, hashlib.sha256).digest()
    return urlsafe_b64encode(payload).decode("ascii") + "." + urlsafe_b64encode(sig).decode("ascii")


def parse_session_token(token: str) -> str | None:
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        payload = urlsafe_b64decode(payload_b64.encode("ascii"))
        sig = urlsafe_b64decode(sig_b64.encode("ascii"))
        expected = hmac.new(_session_secret(), payload, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return None
        username, exp_s = payload.decode("utf-8").split("|", 1)
        if int(exp_s) < int(time.time()):
            return None
        cfg = get_config()
        if username != (cfg.username or "").strip():
            return None
        return username
    except (ValueError, TypeError):
        return None


def set_session_cookie(response: Response, username: str, *, secure: bool = False) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=create_session_token(username),
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=SESSION_DAYS * 86400,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE, path="/")


def session_username(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE) or ""
    if not token:
        return None
    return parse_session_token(token)


# <img> tags cannot send headers, so ONLY these image routes may take ?apikey=.
_QUERY_KEY_ROUTE = re.compile(r"^/api/sources/\d+/(?:poster|fanart)/?$")


def _query_key_allowed(request: Request) -> bool:
    return request.method in {"GET", "HEAD"} and bool(_QUERY_KEY_ROUTE.match(request.url.path or ""))


def _extract_api_key(request: Request) -> str:
    header = (
        request.headers.get("X-Api-Key")
        or request.headers.get("X-API-Key")
        or request.headers.get("x-api-key")
        or ""
    ).strip()
    if header:
        return header
    if _query_key_allowed(request):
        return (
            request.query_params.get("apikey") or request.query_params.get("apiKey") or ""
        ).strip()
    return ""


def api_key_valid(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    try:
        return secrets.compare_digest(provided, expected)
    except (TypeError, ValueError):
        return False


def forms_enabled(cfg=None) -> bool:
    cfg = cfg or get_config()
    method = (getattr(cfg, "authentication_method", None) or "none").strip().lower()
    return method == "forms" and bool((cfg.username or "").strip()) and bool((cfg.password_hash or "").strip())


class ApiKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path or ""
        if request.method == "OPTIONS":
            return await call_next(request)
        if not path.startswith("/api"):
            return await call_next(request)
        if any(path == p or path.rstrip("/") == p for p in _PUBLIC_API_SUFFIXES):
            return await call_next(request)

        cfg = get_config()
        provided_key = _extract_api_key(request)
        expected_key = (cfg.api_key or "").strip()

        # Mobile hubs / scripts: API key always accepted when configured
        if expected_key and api_key_valid(provided_key, expected_key):
            return await call_next(request)

        # Browser Forms session
        if forms_enabled(cfg) and session_username(request):
            return await call_next(request)

        # Legacy: API-key-only mode without Forms
        if not forms_enabled(cfg):
            if not getattr(cfg, "api_auth_required", True):
                return await call_next(request)
            if expected_key and api_key_valid(provided_key, expected_key):
                return await call_next(request)
            return JSONResponse(
                status_code=401,
                content={
                    "detail": "Unauthorized — pass the X-Api-Key header (Settings → General)",
                },
            )

        return JSONResponse(
            status_code=401,
            content={
                "detail": "Unauthorized — log in or pass X-Api-Key",
            },
        )
