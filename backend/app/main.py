from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .api import router as api_router
from .auth import ApiKeyMiddleware
from .config import ensure_auth_credentials, get_config
from .db import init_db
from .paths import project_root, resource_path
from .services.applog import setup_app_logging
from .services.scheduler import start_scheduler, stop_scheduler
from .version import app_version
from .web_security import (
    CORS_HEADERS,
    CORS_METHODS,
    SecurityHeadersMiddleware,
    content_security_policy,
    HostGuardMiddleware,
    cors_origin_regex,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Trust Windows/macOS system CAs (VPN roots like Surfshark) without disabling verify
    try:
        import sys

        if sys.platform.startswith("win"):
            import truststore

            truststore.inject_into_ssl()
    except Exception:
        pass
    setup_app_logging()
    ensure_auth_credentials(get_config())
    init_db()
    # Failed videos are already in the DB / Activity — don't re-spam the log on every boot.
    try:
        from .services import applog, downloader

        recovered = downloader.recover_interrupted_downloads()
        if recovered and (recovered.get("completed") or recovered.get("requeued")):
            applog.log_info(
                f"Startup recovery: completed={recovered.get('completed', 0)} "
                f"requeued={recovered.get('requeued', 0)}",
                source="startup",
            )
    except Exception as exc:
        try:
            from .services import applog

            applog.log_error(f"Startup download recovery failed: {exc}", source="startup")
        except Exception:
            pass
    # Collapse existing playlist posters under their channel (once, in background).
    try:
        import threading

        from .db import SessionLocal
        from .services import monitor

        def _link_playlists() -> None:
            import time

            s = SessionLocal()
            try:
                n = monitor.link_orphan_playlists_fast(s)
                if n:
                    from .services import applog

                    applog.log_info(
                        f"Nested {n} playlist(s) under their channel in the library",
                        source="startup",
                    )
            except Exception as exc:
                s.rollback()
                try:
                    from .services import applog

                    applog.log_error(f"Startup playlist link (fast) failed: {exc}", source="startup")
                except Exception:
                    pass
            finally:
                s.close()
            # YouTube /playlists scrape is slow — don't block boot; cap channels.
            time.sleep(45)
            s2 = SessionLocal()
            try:
                n2 = monitor.link_orphan_playlists(
                    s2, scrape=True, max_channels=5, skip_fast=True
                )
                if n2:
                    from .services import applog

                    applog.log_info(
                        f"Nested {n2} more playlist(s) after YouTube playlist lookup",
                        source="startup",
                    )
            except Exception as exc:
                s2.rollback()
                try:
                    from .services import applog

                    applog.log_error(f"Startup playlist link (scrape) failed: {exc}", source="startup")
                except Exception:
                    pass
            finally:
                s2.close()

        threading.Thread(target=_link_playlists, name="ytarr-link-playlists", daemon=True).start()
    except Exception as exc:
        try:
            from .services import applog

            applog.log_error(f"Startup playlist linker failed to start: {exc}", source="startup")
        except Exception:
            pass
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(title="ytarr", version=app_version(), lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
def _cors_extra_origins() -> list[str]:
    try:
        return list(getattr(get_config(), "cors_allowed_origins", None) or [])
    except Exception:  # noqa: BLE001
        return []


# Allowlist (same origin needs no CORS): localhost, Capacitor WebView, private LAN,
# plus Settings -> cors_allowed_origins. Changes apply after a restart.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=cors_origin_regex(_cors_extra_origins()),
    allow_credentials=False,
    allow_methods=CORS_METHODS,
    allow_headers=CORS_HEADERS,
)
# Auth after CORS so preflight succeeds; middleware stack is LIFO
app.add_middleware(ApiKeyMiddleware)
# Host-header guard outside auth: refuse unexpected DNS names (DNS rebinding).
app.add_middleware(HostGuardMiddleware, extra_hosts=_cors_extra_origins)
# Outermost: security headers on every response (including 401s and preflights)
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(api_router)


def _docs_allowed(request: Request) -> bool:
    """OpenAPI UI only for localhost or authenticated Forms/API-key sessions."""
    from . import auth as auth_mod

    # Real client (not a local reverse proxy) so "localhost" cannot be spoofed via a proxy.
    host = auth_mod.client_ip(request)
    if host in {"127.0.0.1", "::1", "localhost"}:
        return True
    cfg = get_config()
    if auth_mod.forms_enabled(cfg) and auth_mod.session_username(request):
        return True
    key = auth_mod._extract_api_key(request)  # noqa: SLF001
    expected = (cfg.api_key or "").strip()
    return bool(expected and auth_mod.api_key_valid(key, expected))


@app.get("/docs", include_in_schema=False)
def gated_docs(request: Request):
    if not _docs_allowed(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    from fastapi.openapi.docs import get_swagger_ui_html

    return get_swagger_ui_html(openapi_url="/openapi.json", title="ytarr docs")


@app.get("/redoc", include_in_schema=False)
def gated_redoc(request: Request):
    if not _docs_allowed(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    from fastapi.openapi.docs import get_redoc_html

    return get_redoc_html(openapi_url="/openapi.json", title="ytarr docs")


@app.get("/openapi.json", include_in_schema=False)
def gated_openapi(request: Request):
    if not _docs_allowed(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return app.openapi()


# Writable install root (folder with ytarr.exe) / repo root in dev
PROJECT_ROOT = project_root()
FRONTEND_DIST = resource_path("frontend", "dist")


def _request_is_local_browser(request: Request | None) -> bool:
    """True when the TCP peer is loopback and no proxy/forwarding header is present."""
    if request is None or request.client is None:
        return False
    # Any forwarding header marks the request as proxied, even when its value is empty
    # or claims a loopback client.
    for raw_name in request.headers.keys():
        name = str(raw_name).lower().replace("_", "-")
        if name.startswith("x-forwarded-") or name in (
            "forwarded",
            "x-real-ip",
            "via",
            "x-client-ip",
            "true-client-ip",
            "cf-connecting-ip",
            "tailscale-user-login",
        ):
            return False
    host = (request.client.host or "").strip()
    if host.startswith("::ffff:"):
        host = host[7:]
    try:
        import ipaddress

        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def _inject_bootstrap(html: str, request: Request | None = None, nonce: str = "") -> str:
    """Embed bootstrap for the SPA.

    The API key is only embedded for a logged-in Forms session, or for a browser on
    this PC (loopback) when Forms login is off. With login off, anyone else who can
    open the page (LAN/remote) gets no key and must supply it themselves.
    """
    from . import auth as auth_mod

    cfg = ensure_auth_credentials(get_config())
    authenticated = False
    embed_key = False
    if auth_mod.forms_enabled(cfg):
        authenticated = bool(request and auth_mod.session_username(request))
        embed_key = authenticated
    else:
        authenticated = True
        embed_key = _request_is_local_browser(request)
    bootstrap = {
        "apiKey": cfg.api_key if embed_key else "",
        "apiAuthRequired": bool(cfg.api_auth_required),
        "authenticationMethod": cfg.authentication_method or "forms",
        "formsRequired": auth_mod.forms_enabled(cfg),
        "authenticated": authenticated,
        "username": cfg.username if authenticated else "",
        "port": cfg.port,
    }
    # "<" escaped so no config value can ever close the script element early.
    payload = json.dumps(bootstrap).replace("<", "\\u003c")
    nonce_attr = f' nonce="{nonce}"' if nonce else ""
    script = f"<script{nonce_attr}>window.__YTARR__=" + payload + ";</script>"
    if "</head>" in html:
        return html.replace("</head>", script + "</head>", 1)
    return script + html


def _html_with_csp(html: str, request: Request | None) -> HTMLResponse:
    """SPA shell: the bootstrap script is allowed by a per-response CSP nonce."""
    nonce = secrets.token_urlsafe(16)
    resp = HTMLResponse(_inject_bootstrap(html, request, nonce))
    resp.headers["Content-Security-Policy"] = content_security_policy(nonce)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _spa_index(request: Request | None = None) -> HTMLResponse | dict:
    index = FRONTEND_DIST / "index.html"
    if index.exists():
        html = index.read_text(encoding="utf-8")
        return _html_with_csp(html, request)
    return {
        "name": "ytarr",
        "message": "API is running. Build the frontend (npm run build) or open /docs",
        "docs": "/docs",
        "hint": "Set host to 0.0.0.0 and use Settings → General API key for mobile hubs",
    }


@app.get("/")
def root(request: Request):
    return _spa_index(request)


if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


_FAVICONS = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    **{f"favicon-{theme}.png": "image/png" for theme in ("forest", "youtube", "teal", "dark-teal")},
}


@app.get("/{full_path:path}")
def spa_fallback(full_path: str, request: Request):
    if full_path.startswith(("api/", "docs", "openapi", "redoc")):
        raise HTTPException(status_code=404, detail="Not Found")
    media_type = _FAVICONS.get(full_path)
    if media_type:
        icon = FRONTEND_DIST / full_path
        if not icon.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(icon, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})
    index = FRONTEND_DIST / "index.html"
    if index.exists():
        html = index.read_text(encoding="utf-8")
        return _html_with_csp(html, request)
    raise HTTPException(status_code=404, detail="Frontend not built")


def create_app() -> FastAPI:
    return app
