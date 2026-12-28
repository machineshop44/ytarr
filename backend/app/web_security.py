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
