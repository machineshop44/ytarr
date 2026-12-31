"""Browser-facing hardening: CORS allowlist and security headers."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

# Loopback, Capacitor/Ionic WebViews (Arrs Hub Mobile), and private LAN origins.
_BUILTIN_ORIGIN_PATTERNS = [
    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?",
    r"(?:capacitor|ionic)://localhost",
    r"https?://10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?::\d+)?",
    r"https?://192\.168\.\d{1,3}\.\d{1,3}(?::\d+)?",
    r"https?://172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}(?::\d+)?",
]


def normalize_origin(value: str) -> str:
    """scheme://host[:port] (lower-case, no path), or '' when invalid."""
    raw = (value or "").strip().rstrip("/")
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https", "capacitor", "ionic"} or not parts.hostname:
        return ""
    if parts.path or parts.query or parts.fragment or parts.username or parts.password:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def cors_origin_regex(extra_origins: list[str] | None = None) -> str:
    patterns = list(_BUILTIN_ORIGIN_PATTERNS)
    for origin in extra_origins or []:
        norm = normalize_origin(origin)
        if norm:
            patterns.append(re.escape(norm))
    return "^(?:" + "|".join(patterns) + ")$"


CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]
CORS_HEADERS = ["Content-Type", "X-Api-Key", "Accept", "Authorization"]

def content_security_policy(nonce: str = "") -> str:
    """Single-page app served from this origin. Google Fonts + remote thumbnails are the
    only off-origin loads; inline styles are used by the UI. The server-injected bootstrap
    script is allowed by a per-response nonce (no 'unsafe-inline' for scripts)."""
    script_src = "script-src 'self'" + (f" 'nonce-{nonce}'" if nonce else "")
    return "; ".join(
        [
            "default-src 'self'",
            script_src,
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src 'self' data: https://fonts.gstatic.com",
            "img-src 'self' data: blob: https:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


CONTENT_SECURITY_POLICY = content_security_policy()

SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"cross-origin-opener-policy", b"same-origin"),
]


class SecurityHeadersMiddleware:
    """Pure ASGI so it also covers auth errors, CORS preflights and static files."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                for key, value in SECURITY_HEADERS:
                    if key not in present:
                        headers.append((key, value))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# ---------------------------------------------------------------------------
# Host-header guard (DNS-rebinding protection)
# ---------------------------------------------------------------------------

import ipaddress
import socket


def _host_only(value: str) -> str:
    """Host header without port, lower-case, no trailing dot."""
    raw = (value or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end > 0 else ""
    if raw.count(":") == 1:
        raw = raw.split(":", 1)[0]
    return raw.rstrip(".")


def _local_host_names() -> set[str]:
    names = {"localhost"}
    try:
        hn = socket.gethostname().strip().lower().rstrip(".")
        if hn:
            names.add(hn)
            names.add(hn.split(".", 1)[0])
    except OSError:
        pass
    return names


def host_header_allowed(host_header: str, extra_hosts: list[str] | None = None) -> bool:
    """Allow IP literals, localhost, this PC's own name, and configured hosts.

    A DNS-rebinding attack reaches the app through an attacker-controlled DNS name,
    so other DNS names are refused. Direct access by IP (LAN or remote) still works.
    """
    host = _host_only(host_header)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host in _local_host_names():
        return True
    for extra in extra_hosts or []:
        candidate = _host_only(str(extra))
        if "://" in str(extra):
            candidate = (urlsplit(str(extra).strip()).hostname or "").lower()
        if candidate and candidate == host:
            return True
    return False


class HostGuardMiddleware:
    """Pure ASGI: reject requests whose Host header is an unexpected DNS name."""

    def __init__(self, app, extra_hosts=None) -> None:
        self.app = app
        self.extra_hosts = extra_hosts or (lambda: [])

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = ""
        for key, value in scope.get("headers") or []:
            if key == b"host":
                host = value.decode("latin-1")
                break
        try:
            extra = list(self.extra_hosts() or [])
        except Exception:  # noqa: BLE001
            extra = []
        if not host_header_allowed(host, extra):
            body = b'{"detail":"Invalid Host header"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 400,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
