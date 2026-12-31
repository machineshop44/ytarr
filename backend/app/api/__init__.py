from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from ..config import (
    config_file_path,
    get_config,
    get_listen_bind,
    restart_required_for_bind,
    set_config,
    resolve_paths,
    ensure_api_key,
    ensure_auth_credentials,
    clear_first_run_password_file,
    regenerate_api_key,
)
from ..db import get_db
from ..models import DownloadJob, MonitoredSource, Video, VideoStatus
from ..schemas import (
    AuthStatusOut,
    DashboardOut,
    DiscoverHitOut,
    DiscoverResponse,
    DiscoverSectionOut,
    DownloadJobOut,
    FolderBrowseIn,
    HealthOut,
    LoginIn,
    LoginOut,
    PlaylistEntriesResponse,
    PlaylistEntryOut,
    PlexProbeIn,
    PosterChoiceIn,
    RenameApplyIn,
    RenameApplyOut,
    NamingPreviewOut,
    RenameItemOut,
    RenamePreviewOut,
    RenumberItemOut,
    RenumberPreviewOut,
    WatchRulesOut,
    SearchHitOut,
    SearchResponse,
    ChangePasswordIn,
    SettingsOut,
    SettingsUpdate,
    YouTubeCookiesIn,
    YouTubeCookiesStatus,
    SourceCreate,
    SourceOut,
    SourceUpdate,
    SystemLogsOut,
    SystemStatusOut,
    VideoOut,
)
from ..services import discover, downloader, monitor, rename, scheduler
from ..services import activity, folders, images, path_policy, title_rules, youtube_cookies, ytdlp
from .. import auth as auth_mod

router = APIRouter(prefix="/api")


def _settings_out(cfg) -> SettingsOut:
    data = cfg.model_dump()
    data.pop("password_hash", None)
    data["has_password"] = bool((cfg.password_hash or "").strip())
    data["config_path"] = str(config_file_path())
    bind = get_listen_bind()
    if bind:
        data["listen_host"], data["listen_port"] = bind
    else:
        data["listen_host"] = None
        data["listen_port"] = None
    data["restart_required"] = restart_required_for_bind(cfg)
    return SettingsOut(**data)


def _source_out(
    db: Session,
    source: MonitoredSource,
    *,
    counts: dict[str, int] | None = None,
    nested: int | None = None,
) -> SourceOut:
    if counts is None:
        counts = dict(
            db.query(Video.status, func.count(Video.id))
            .filter(Video.source_id == source.id)
            .group_by(Video.status)
            .all()
        )
    if nested is None:
        nested = 0
        if source.source_type == "channel":
            nested = (
                db.query(func.count(MonitoredSource.id))
                .filter(MonitoredSource.parent_source_id == source.id)
                .filter(MonitoredSource.source_type == "playlist")
                .scalar()
                or 0
            )
    return SourceOut(
        id=source.id,
        url=source.url,
        title=source.title,
        yt_id=source.yt_id,
        source_type=source.source_type,
        enabled=source.enabled,
        monitor_mode=source.monitor_mode,
        description=getattr(source, "description", None),
        subscriber_count=getattr(source, "subscriber_count", None),
        quality=getattr(source, "quality", "") or "",
        media_type=getattr(source, "media_type", "video") or "video",
        folder_name=source.folder_name,
        poster_path=source.poster_path,
        fanart_path=source.fanart_path,
        parent_source_id=getattr(source, "parent_source_id", None),
        tags=getattr(source, "tags", "") or "",
        season_number=int(getattr(source, "season_number", None) or 1),
        naming_mode=source.naming_mode or "episode",
        video_codec=source.video_codec or "",
        container=source.container or "",
        subtitles=source.subtitles or "",
        delete_watched_days=int(source.delete_watched_days or 0),
        keep_last=int(source.keep_last or 0),
        skip_title_keywords=source.skip_title_keywords or "",
        require_title_keywords=source.require_title_keywords or "",
        custom_poster=bool(source.custom_poster),
        poster_version=int(source.poster_version or 0),
        last_checked=source.last_checked,
        initialized=source.initialized,
        created_at=source.created_at,
        video_count=sum(counts.values()),
        wanted_count=counts.get(VideoStatus.WANTED.value, 0),
        downloaded_count=counts.get(VideoStatus.DOWNLOADED.value, 0),
        nested_playlist_count=int(nested),
    )


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    cfg = get_config()
    ok, version, err = ytdlp.get_version()
    bind = get_listen_bind()
    # Public health stays minimal — no auth posture / filesystem paths for scanners
    status = "ok" if ok else "degraded"
    return HealthOut(
        status=status,
        ytdlp_ok=ok,
        ytdlp_version=version,
        ytdlp_error=err,
        library_root="",
        library_exists=False,
        config_path="",
        configured_host="",
        listen_host=bind[0] if bind else None,
        listen_port=bind[1] if bind else None,
        restart_required=False,
        warnings=[],
    )


def _request_is_https(request: Request | None) -> bool:
    if request is None:
        return False
    if request.url.scheme == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def _auth_health_warnings(cfg, request: Request | None = None) -> list[str]:
    warnings: list[str] = []
    if not auth_mod.forms_enabled(cfg):
        warnings.append(
            "Forms login is not active — only the API key protects ytarr. "
            "Set a username and password in Settings → General."
        )
    if getattr(cfg, "password_change_required", False):
        warnings.append(
            "This install is still using its one-time first-run password. "
            "Choose a new password (Settings → General)."
        )
    cookies_file = (getattr(cfg, "ytdlp_cookies_path", "") or "").strip()
    browser = (getattr(cfg, "ytdlp_cookies_from_browser", "") or "").strip().lower()
    if browser in {"chrome", "edge", "brave", "chromium"} and not (
        cookies_file and Path(cookies_file).is_file()
    ):
        warnings.append(
            f"Cookies from browser is set to {browser.title()} without a cookies.txt file. "
            "Chrome/Edge often lock or encrypt the cookie DB on Windows — prefer Off + "
            "a Netscape cookies.txt, or Firefox. Settings → Download Clients."
        )
    host = (cfg.host or "").strip()
    if host in {"0.0.0.0", "::", "[::]"} and not auth_mod.forms_enabled(cfg) and not getattr(
        cfg, "api_auth_required", True
    ):
        warnings.append(
            "Listening on all interfaces with authentication disabled — "
            "enable Forms login or API key auth, or bind to 127.0.0.1."
        )
    if host in {"0.0.0.0", "::", "[::]"} and not _request_is_https(request):
        warnings.append(
            "ytarr listens on all interfaces over plain HTTP, so the login, session and API key "
            "are not encrypted on the network. Keep port 8199 off the internet or reach it "
            "through a VPN or an HTTPS reverse proxy."
        )
    from ..services import ytdlp as ytdlp_svc

    if not ytdlp_svc._js_runtime_args():
        warnings.append(
            "No JavaScript runtime (Node.js or Deno) is installed. "
            "YouTube downloads return HTTP 403 without one. "
            "Install Node.js or Deno on this PC, then restart ytarr."
        )
    return warnings


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(db: Session = Depends(get_db)) -> DashboardOut:
    ok, version, _ = ytdlp.get_version()
    statuses = dict(db.query(Video.status, func.count(Video.id)).group_by(Video.status).all())
    queue_size = (
        db.query(func.count(DownloadJob.id))
        .filter(DownloadJob.status.in_(["queued", "downloading"]))
        .scalar()
        or 0
    )
    return DashboardOut(
        sources=db.query(func.count(MonitoredSource.id)).scalar() or 0,
        enabled_sources=db.query(func.count(MonitoredSource.id))
        .filter(MonitoredSource.enabled.is_(True))
        .scalar()
        or 0,
        videos=sum(statuses.values()),
        wanted=statuses.get(VideoStatus.WANTED.value, 0),
        downloading=statuses.get(VideoStatus.DOWNLOADING.value, 0),
        downloaded=statuses.get(VideoStatus.DOWNLOADED.value, 0),
        failed=statuses.get(VideoStatus.FAILED.value, 0),
        queue_size=queue_size,
        ytdlp_ok=ok,
        ytdlp_version=version,
        downloads_paused=bool(get_config().downloads_paused),
    )


@router.get("/activity")
def current_activity(db: Session = Depends(get_db)) -> dict:
    """What ytarr is doing right now, for the top-bar activity indicator."""
    jobs = (
        db.query(DownloadJob)
        .options(joinedload(DownloadJob.video).joinedload(Video.source))
        .filter(DownloadJob.status == "downloading")
        .order_by(DownloadJob.id.asc())
        .limit(10)
        .all()
    )
    queued = (
        db.query(func.count(DownloadJob.id)).filter(DownloadJob.status == "queued").scalar() or 0
    )
    failed = (
        db.query(func.count(Video.id)).filter(Video.status == VideoStatus.FAILED.value).scalar()
        or 0
    )
    last = db.query(func.max(MonitoredSource.last_checked)).scalar()
    next_check = next(
        (t["next_run_time"] for t in scheduler.list_tasks() if t["id"] == "monitor"), None
    )
    return {
        "tasks": activity.running(),
        "downloads": [
            {
                "id": j.id,
                "title": j.video.title if j.video else "",
                "source_title": j.video.source.title if j.video and j.video.source else "",
                "progress": float(j.progress or 0),
            }
            for j in jobs
        ],
        "queued": int(queued),
        "failed": int(failed),
        "downloads_paused": bool(get_config().downloads_paused),
        "last_checked": last.isoformat() + "Z" if last else None,
        "next_check": next_check,
    }


@router.get("/ping")
def ping() -> dict:
    return {"ok": True, "app": "ytarr"}


@router.get("/auth/status", response_model=AuthStatusOut)
def auth_status(request: Request) -> AuthStatusOut:
    cfg = ensure_auth_credentials(get_config())
    user = auth_mod.session_username(request)
    return AuthStatusOut(
        authentication_method=(cfg.authentication_method or "none"),
        forms_required=auth_mod.forms_enabled(cfg),
        authenticated=bool(user)
        or (not auth_mod.forms_enabled(cfg) and not getattr(cfg, "api_auth_required", True)),
        username=user,
        password_change_required=bool(user) and bool(getattr(cfg, "password_change_required", False)),
    )


@router.post("/auth/change-password")
def change_password(body: ChangePasswordIn, request: Request) -> dict:
    """Replace the password. Requires a signed-in session and the current password."""
    cfg = ensure_auth_credentials(get_config())
    session_user = auth_mod.session_username(request)
    if not session_user:
        raise HTTPException(status_code=401, detail="Sign in first")
    client = auth_mod.login_key(auth_mod.client_ip(request, cfg), session_user)
    wait = auth_mod.login_retry_after(client)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts — try again in {wait}s",
            headers={"Retry-After": str(wait)},
        )
    if not auth_mod.verify_password(body.current_password, cfg.password_hash):
        auth_mod.record_login_failure(client)
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if body.new_password == body.current_password:
        raise HTTPException(status_code=400, detail="Choose a different password")
    cfg.password_hash = auth_mod.hash_password(body.new_password)
    cfg.password_change_required = False
    updated = set_config(cfg)
    clear_first_run_password_file(updated)
    return {"ok": True}


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, response: Response, request: Request) -> LoginOut:
    cfg = ensure_auth_credentials(get_config())
    if not auth_mod.forms_enabled(cfg):
        raise HTTPException(status_code=400, detail="Forms authentication is disabled")
    user = (body.username or "").strip()
    client = auth_mod.login_key(auth_mod.client_ip(request, cfg), user)
    wait = auth_mod.login_retry_after(client)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed login attempts — try again in {wait}s",
            headers={"Retry-After": str(wait)},
        )
    if user != (cfg.username or "").strip() or not auth_mod.verify_password(
        body.password or "", cfg.password_hash
    ):
        auth_mod.record_login_failure(client)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    auth_mod.record_login_success(client)
    auth_mod.set_session_cookie(response, user, secure=request.url.scheme == "https")
    return LoginOut(ok=True, username=user, api_key=cfg.api_key or "")


@router.post("/logout")
def logout(response: Response) -> dict:
    auth_mod.clear_session_cookie(response)
    return {"ok": True}


@router.get("/system/status", response_model=SystemStatusOut)
def system_status() -> SystemStatusOut:
    """Lightweight status for mobile hubs / Arr-style clients."""
    from ..version import app_version

    cfg = get_config()
    method = "forms" if auth_mod.forms_enabled(cfg) else "apiKey"
    return SystemStatusOut(
        version=app_version(),
        authentication=method,
        api_auth_required=bool(getattr(cfg, "api_auth_required", True)),
    )


@router.get("/system/health", response_model=HealthOut)
def system_health(request: Request) -> HealthOut:
    """Authenticated health with library paths, bind, and security warnings."""
    cfg = get_config()
    ok, version, err = ytdlp.get_version()
    bind = get_listen_bind()
    warnings = _auth_health_warnings(cfg, request)
    status = "ok" if ok and not warnings else ("degraded" if not ok else "ok")
    if warnings and ok:
        status = "warning"
    return HealthOut(
        status=status,
        ytdlp_ok=ok,
        ytdlp_version=version,
        ytdlp_error=err,
        library_root=cfg.library_root,
        library_exists=Path(cfg.library_root).exists(),
        config_path=str(config_file_path()),
        configured_host=(cfg.host or "").strip(),
        listen_host=bind[0] if bind else None,
        listen_port=bind[1] if bind else None,
        restart_required=restart_required_for_bind(cfg),
        warnings=warnings,
    )


@router.get("/system/logs", response_model=SystemLogsOut)
def system_logs(max_bytes: int = 256_000) -> SystemLogsOut:
    """Tail of the application log for System → Log (copy/paste friendly)."""
    from ..services import applog

    path = applog.setup_app_logging()
    text = applog.read_log_text(max_bytes=max(8_000, min(max_bytes, 1_000_000)))
    return SystemLogsOut(path=str(path), text=text)


@router.delete("/system/logs")
def clear_system_logs() -> dict:
    """Empty application / tray logs (Sonarr-style clear)."""
    from ..services import applog

    return applog.clear_logs()


@router.post("/videos/ignore-wanted")
def ignore_wanted_videos(
    source_id: int | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Bulk-ignore Wanted / queued / downloading episodes (optional per-series filter)."""
    return monitor.ignore_wanted(db, source_id=source_id)


@router.post("/videos/retry-ignored")
def retry_ignored_videos(db: Session = Depends(get_db)) -> dict:
    """Put every ignored episode back on the download queue."""
    videos = db.query(Video).filter(Video.status == VideoStatus.IGNORED.value).all()
    n = 0
    for video in videos:
        video.status = VideoStatus.WANTED.value
        video.error = None
        video.retry_count = 0
        db.add(video)
        n += 1
    if n:
        db.commit()
    queued = downloader.enqueue_wanted(db, limit=2000) if n else 0
    return {
        "ok": True,
        "retried": n,
        "queued": queued,
        "downloads_paused": bool(get_config().downloads_paused),
    }


@router.post("/videos/retry-failed")
def retry_failed_videos(db: Session = Depends(get_db)) -> dict:
    """Put every failed episode back on the download queue."""
    videos = db.query(Video).filter(Video.status == VideoStatus.FAILED.value).all()
    n = 0
    for video in videos:
        video.status = VideoStatus.WANTED.value
        video.error = None
        video.retry_count = 0
        db.add(video)
        n += 1
    if n:
        db.commit()
    queued = downloader.enqueue_wanted(db, limit=2000) if n else 0
    return {
        "ok": True,
        "retried": n,
        "queued": queued,
        "downloads_paused": bool(get_config().downloads_paused),
    }


@router.post("/videos/clear-failed")
def clear_failed_videos(db: Session = Depends(get_db)) -> dict:
    """Mark all failed videos as ignored — clears the System nav badge."""
    videos = db.query(Video).filter(Video.status == VideoStatus.FAILED.value).all()
    n = 0
    for video in videos:
        video.status = VideoStatus.IGNORED.value
        note = "Cleared from failed"
        if video.error and note not in video.error:
            video.error = f"{video.error} ({note})"
        else:
            video.error = note
        db.add(video)
        monitor.cancel_jobs_for_video(db, video, reason="Cleared from failed")
        n += 1
    db.commit()
    return {"ok": True, "cleared": n}


@router.get("/settings", response_model=SettingsOut)
def get_settings() -> SettingsOut:
    cfg = ensure_auth_credentials(get_config())
    return _settings_out(cfg)


@router.put("/settings", response_model=SettingsOut)
def update_settings(body: SettingsUpdate) -> SettingsOut:
    cfg = ensure_auth_credentials(get_config())
    data = cfg.model_dump()
    payload = body.model_dump(exclude_unset=True)
    new_password = payload.pop("password", None)
    # Executables / cookie file are validated; values already saved are grandfathered
    # so an upgrade can never break a running install.
    try:
        if "ytdlp_path" in payload and payload["ytdlp_path"] is not None:
            payload["ytdlp_path"] = path_policy.validate_ytdlp_path(
                payload["ytdlp_path"], cfg.ytdlp_path
            )
        if "ffmpeg_path" in payload and payload["ffmpeg_path"] is not None:
            payload["ffmpeg_path"] = path_policy.validate_ffmpeg_path(
                payload["ffmpeg_path"], cfg.ffmpeg_path
            )
        if "ytdlp_cookies_path" in payload and payload["ytdlp_cookies_path"] is not None:
            payload["ytdlp_cookies_path"] = path_policy.validate_cookies_path(
                payload["ytdlp_cookies_path"],
                cfg.ytdlp_cookies_path,
                str(youtube_cookies.cookies_file_path()),
            )
        if payload.get("skip_title_keywords") is not None:
            payload["skip_title_keywords"] = title_rules.normalize(payload["skip_title_keywords"])
        if payload.get("trusted_proxies") is not None:
            import ipaddress

            cleaned: list[str] = []
            for item in payload["trusted_proxies"]:
                item = str(item).strip()
                if not item:
                    continue
                try:
                    ipaddress.ip_network(item, strict=False)
                except ValueError as exc:
                    raise ValueError(f"Trusted proxy '{item[:60]}' is not an IP address or CIDR") from exc
                cleaned.append(item)
            payload["trusted_proxies"] = cleaned
        if payload.get("cors_allowed_origins") is not None:
            from ..web_security import normalize_origin

            origins: list[str] = []
            for item in payload["cors_allowed_origins"]:
                item = str(item).strip()
                if not item:
                    continue
                norm = normalize_origin(item)
                if not norm:
                    raise ValueError(
                        f"Origin '{item[:60]}' must look like https://host[:port] (no path)"
                    )
                origins.append(norm)
            payload["cors_allowed_origins"] = origins
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    changed_exec = [
        k
        for k in ("ytdlp_path", "ffmpeg_path", "ytdlp_cookies_path")
        if k in payload
        and payload[k] is not None
        and (payload[k] or "").strip() != (getattr(cfg, k, "") or "").strip()
    ]
    for key, value in payload.items():
        if value is not None and key not in {
            "api_key",
            "password_hash",
            "password_change_required",
        }:
            data[key] = value
    data["api_key"] = cfg.api_key
    data["password_hash"] = cfg.password_hash
    data["password_change_required"] = cfg.password_change_required
    password_changed = False
    if new_password is not None and str(new_password).strip():
        data["password_hash"] = auth_mod.hash_password(str(new_password).strip())
        data["password_change_required"] = False
        password_changed = True
    if data.get("authentication_method") not in {"none", "forms"}:
        data["authentication_method"] = "forms"
    updated = set_config(resolve_paths(type(cfg)(**data)))
    if password_changed:
        clear_first_run_password_file(updated)
    if changed_exec:
        try:
            from ..services import applog

            applog.log_info(
                "Settings changed: " + ", ".join(changed_exec) + " (values not logged)",
                source="settings",
            )
        except Exception:
            pass
    try:
        scheduler.reschedule_monitor()
    except Exception:
        pass
    return _settings_out(updated)


@router.post("/settings/browse-folders")
def browse_folders(body: FolderBrowseIn, request: Request) -> dict:
    """List folder names on this PC for the library folder picker."""
    cfg = get_config()
    if auth_mod.forms_enabled(cfg) and not auth_mod.session_username(request):
        raise HTTPException(status_code=403, detail="Sign in to ytarr to browse folders")
    try:
        return folders.browse(body.path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/settings/hub-addresses")
def hub_addresses() -> dict:
    """Addresses Arrs Hub can use to reach this ytarr."""
    import ipaddress
    import socket

    cfg = get_config()
    host, port = get_listen_bind() or (cfg.host, cfg.port)
    host = (host or "127.0.0.1").strip()
    network: list[str] = []
    if host in {"0.0.0.0", "::", "[::]"}:
        local = f"http://127.0.0.1:{port}"
        found: list[str] = []
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))  # no packet is sent
                found.append(probe.getsockname()[0])
        except OSError:
            pass
        try:
            found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
        except OSError:
            pass
        for ip in dict.fromkeys(found):
            addr = ipaddress.ip_address(ip)
            if not (addr.is_loopback or addr.is_link_local or addr.is_unspecified):
                network.append(f"http://{ip}:{port}")
    else:
        shown = f"[{host}]" if ":" in host and not host.startswith("[") else host
        local = f"http://{shown}:{port}"
        if host not in {"127.0.0.1", "localhost", "::1", "[::1]"}:
            network.append(local)
    return {"local": local, "network": network[:4]}


@router.post("/settings/regenerate-api-key", response_model=SettingsOut)
def regenerate_settings_api_key() -> SettingsOut:
    """Issue a new API key (invalidates the previous one for hubs)."""
    updated = regenerate_api_key()
    return _settings_out(updated)


@router.get("/settings/youtube-cookies", response_model=YouTubeCookiesStatus)
def get_youtube_cookies_status() -> YouTubeCookiesStatus:
    return YouTubeCookiesStatus(**youtube_cookies.status())


@router.post("/settings/youtube-cookies", response_model=YouTubeCookiesStatus)
def save_youtube_cookies(body: YouTubeCookiesIn) -> YouTubeCookiesStatus:
    try:
        return YouTubeCookiesStatus(**youtube_cookies.save_cookies_text(body.content))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/settings/youtube-cookies", response_model=YouTubeCookiesStatus)
def delete_youtube_cookies() -> YouTubeCookiesStatus:
    return YouTubeCookiesStatus(**youtube_cookies.clear_cookies())


@router.get("/search", response_model=SearchResponse)
def search_youtube(
    q: str,
    kind: str = "channel",
    limit: int = 12,
) -> SearchResponse:
    query = (q or "").strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Query must be at least 2 characters")
    try:
        hits = ytdlp.search_youtube(query, kind=kind, limit=limit)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SearchResponse(
        query=query,
        kind=kind,
        results=[SearchHitOut(**h.__dict__) for h in hits],
    )


@router.get("/discover", response_model=DiscoverResponse)
def discover_similar(
    max_tags: int = 8,
    per_tag: int = 8,
    enrich: bool = True,
    db: Session = Depends(get_db),
) -> DiscoverResponse:
    """Radarr Discover — suggest channels from tags/topics in your library."""
    max_tags = max(1, min(int(max_tags), 12))
    per_tag = max(1, min(int(per_tag), 12))
    try:
        sections = discover.discover_from_library(
            db,
            max_tags=max_tags,
            per_tag=per_tag,
            enrich_remote=enrich,
        )
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    channel_count = (
        db.query(MonitoredSource)
        .filter(MonitoredSource.source_type == "channel")
        .count()
    )
    return DiscoverResponse(
        library_channels=channel_count,
        sections=[
            DiscoverSectionOut(
                tag=s.tag,
                source=s.source,
                based_on=s.based_on,
                weight=s.weight,
                results=[DiscoverHitOut(**h.__dict__) for h in s.results],
            )
            for s in sections
        ],
    )


@router.get("/search/playlists", response_model=SearchResponse)
def list_channel_playlists(url: str, limit: int = 100) -> SearchResponse:
    """Browse a channel's playlists (Lidarr-style album picker)."""
    channel_url = (url or "").strip()
    if len(channel_url) < 8:
        raise HTTPException(status_code=400, detail="Channel URL required")
    limit = max(1, min(int(limit), 200))
    try:
        hits = ytdlp.list_channel_playlists(channel_url, limit=limit)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SearchResponse(
        query=channel_url,
        kind="playlist",
        results=[SearchHitOut(**h.__dict__) for h in hits],
    )


@router.get("/search/entries", response_model=PlaylistEntriesResponse)
def list_url_entries(url: str, limit: int = 100) -> PlaylistEntriesResponse:
    """Preview videos in a channel uploads feed or playlist (members-only filtered)."""
    target = (url or "").strip()
    if len(target) < 8:
        raise HTTPException(status_code=400, detail="URL required")
    limit = max(1, min(int(limit), 2000))
    try:
        entries = ytdlp.list_entries(target, limit=limit)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return PlaylistEntriesResponse(
        url=target,
        entries=[
            PlaylistEntryOut(
                video_id=e.video_id,
                title=e.title,
                published_at=e.published_at,
                duration=e.duration,
                thumbnail_url=e.thumbnail_url,
                url=e.url,
            )
            for e in entries
        ],
    )


@router.get("/sources", response_model=list[SourceOut])
def list_sources(db: Session = Depends(get_db)) -> list[SourceOut]:
    sources = db.query(MonitoredSource).order_by(MonitoredSource.title.asc()).all()
    if not sources:
        return []
    ids = [s.id for s in sources]
    count_rows = (
        db.query(Video.source_id, Video.status, func.count(Video.id))
        .filter(Video.source_id.in_(ids))
        .group_by(Video.source_id, Video.status)
        .all()
    )
    counts_by_source: dict[int, dict[str, int]] = {i: {} for i in ids}
    for source_id, status, n in count_rows:
        counts_by_source.setdefault(int(source_id), {})[str(status)] = int(n)
    nested_rows = (
        db.query(MonitoredSource.parent_source_id, func.count(MonitoredSource.id))
        .filter(MonitoredSource.parent_source_id.in_(ids))
        .filter(MonitoredSource.source_type == "playlist")
        .group_by(MonitoredSource.parent_source_id)
        .all()
    )
    nested_by_parent = {int(pid): int(n) for pid, n in nested_rows if pid is not None}
    return [
        _source_out(
            db,
            s,
            counts=counts_by_source.get(s.id, {}),
            nested=nested_by_parent.get(s.id, 0) if s.source_type == "channel" else 0,
        )
        for s in sources
    ]


@router.post("/sources", response_model=SourceOut)
def create_source(body: SourceCreate, db: Session = Depends(get_db)) -> SourceOut:
    try:
        source = monitor.add_source(
            db,
            body.url,
            mode=body.mode,
            quality=body.quality or "",
            media_type=body.media_type or "video",
            wanted_video_ids=body.wanted_video_ids,
            title=body.title,
            yt_id=body.yt_id,
            thumbnail_url=body.thumbnail_url,
            channel=body.channel,
            parent_source_id=body.parent_source_id,
        )
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _source_out(db, source)


@router.post("/sources/{source_id}/search-monitored")
def search_monitored_source(source_id: int, db: Session = Depends(get_db)) -> dict:
    """Search only already-monitored missing episodes (does not queue unmonitored SEEN)."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    sid = source.id

    def _run() -> None:
        from ..db import SessionLocal

        sdb = SessionLocal()
        try:
            src = sdb.get(MonitoredSource, sid)
            if not src:
                return
            monitor.search_monitored_source(sdb, src)
        except Exception as exc:  # noqa: BLE001
            try:
                from ..services import applog

                applog.log_error(f"Search monitored source {sid} failed: {exc}", source="monitor")
            except Exception:
                pass
        finally:
            sdb.close()

    threading.Thread(target=_run, name=f"ytarr-search-mon-{sid}", daemon=True).start()
    return {"ok": True, "source_id": sid, "async": True, "started": True}


@router.post("/sources/{source_id}/backfill")
def backfill_source(
    source_id: int,
    include_ignored: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    """Download all: queue every SEEN episode (explicit — not Search Monitored)."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    sid = source.id
    include = bool(include_ignored)

    def _run() -> None:
        from ..db import SessionLocal

        sdb = SessionLocal()
        try:
            src = sdb.get(MonitoredSource, sid)
            if not src:
                return
            monitor.backfill_source(sdb, src, include_ignored=include)
        except Exception as exc:  # noqa: BLE001
            try:
                from ..services import applog

                applog.log_error(f"Backfill source {sid} failed: {exc}", source="monitor")
            except Exception:
                pass
        finally:
            sdb.close()

    threading.Thread(target=_run, name=f"ytarr-backfill-{sid}", daemon=True).start()
    return {"ok": True, "source_id": sid, "async": True, "started": True}


@router.get("/sources/{source_id}", response_model=SourceOut)
def get_source(source_id: int, db: Session = Depends(get_db)) -> SourceOut:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    return _source_out(db, source)


@router.patch("/sources/{source_id}", response_model=SourceOut)
def patch_source(
    source_id: int, body: SourceUpdate, db: Session = Depends(get_db)
) -> SourceOut:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    old_quality = (source.quality or "").strip().lower()
    if body.enabled is not None:
        source.enabled = body.enabled
    if body.title is not None:
        source.title = body.title
    folder_move: dict | None = None
    if body.folder_name is not None and not source.parent_source_id:
        try:
            folder_move = rename.retarget_show_folder(db, source, body.folder_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        db.refresh(source)
    if body.monitor_mode is not None:
        source.monitor_mode = body.monitor_mode
    if body.quality is not None:
        source.quality = body.quality.strip().lower()
    if body.media_type is not None:
        source.media_type = body.media_type
    if body.tags is not None:
        # Normalize: comma-separated unique labels
        parts = [p.strip() for p in str(body.tags).split(",") if p.strip()]
        source.tags = ", ".join(dict.fromkeys(parts))
    if body.parent_source_id is not None:
        parent = db.get(MonitoredSource, int(body.parent_source_id))
        if not parent:
            raise HTTPException(status_code=400, detail="parent_source_id does not exist")
        if (parent.source_type or "").lower() != "channel":
            raise HTTPException(status_code=400, detail="parent_source_id must be a channel")
        source.parent_source_id = int(body.parent_source_id)
    old_naming = source.naming_mode or "episode"
    for field in ("naming_mode", "video_codec", "container", "subtitles"):
        value = getattr(body, field)
        if value is not None:
            setattr(source, field, value)
    if body.delete_watched_days is not None:
        source.delete_watched_days = body.delete_watched_days
    if body.keep_last is not None:
        source.keep_last = body.keep_last
    for field in ("skip_title_keywords", "require_title_keywords"):
        value = getattr(body, field)
        if value is not None:
            setattr(source, field, title_rules.normalize(value))
    db.add(source)
    db.commit()
    db.refresh(source)
    if (source.naming_mode or "episode") != old_naming and not (
        folder_move and folder_move.get("changed")
    ):
        # Filenames follow the naming mode — rename this series on disk (background)
        from ..db import SessionLocal

        sid = source.id

        date_mode = source.naming_mode == "date"

        def _rename_bg() -> None:
            s = SessionLocal()
            try:
                row = s.get(MonitoredSource, sid)
                if date_mode and row is not None:
                    monitor.refresh_exact_dates(s, row)
                _notify_renamed_folders(rename.apply_renames(s, source_id=sid))
            except Exception:
                s.rollback()
            finally:
                s.close()

        threading.Thread(target=_rename_bg, name=f"ytarr-rename-{sid}", daemon=True).start()
    if folder_move and folder_move.get("changed"):
        from ..db import SessionLocal

        move_ids = [int(i) for i in folder_move.get("source_ids") or []]
        date_mode_move = source.naming_mode == "date"

        def _folder_rename_bg() -> None:
            s = SessionLocal()
            try:
                for sid in move_ids:
                    row = s.get(MonitoredSource, sid)
                    if date_mode_move and row is not None and not row.parent_source_id:
                        monitor.refresh_exact_dates(s, row)
                    _notify_renamed_folders(rename.apply_renames(s, source_id=sid))
            except Exception:
                s.rollback()
            finally:
                s.close()

        threading.Thread(
            target=_folder_rename_bg, name=f"ytarr-folder-{source.id}", daemon=True
        ).start()
    # Quality upgrade: re-queue downloaded episodes when quality preset changes.
    # Keep the existing file until a new download succeeds (organize replaces it).
    new_quality = (source.quality or "").strip().lower()
    if body.quality is not None and new_quality and new_quality != old_quality:
        bumped = 0
        for video in db.query(Video).filter(Video.source_id == source.id).all():
            if video.status == VideoStatus.DOWNLOADED.value:
                video.status = VideoStatus.WANTED.value
                video.error = f"Quality upgrade → {new_quality}"
                # Clear path so twin-reuse / organize won't short-circuit on the old file
                # for THIS source; twins under other sources are left alone.
                video.file_path = None
                db.add(video)
                bumped += 1
        if bumped:
            db.commit()
            downloader.enqueue_wanted(db)
    return _source_out(db, source)


@router.delete("/sources/{source_id}")
def delete_source(
    source_id: int,
    delete_files: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    media = getattr(source, "media_type", "video") or "video"
    root = Path(get_config().music_library_root if media == "audio" else get_config().library_root)
    show_dir = root / monitor.show_disk_folder(db, source)
    result = monitor.delete_source_tree(db, source, delete_files=delete_files)
    if delete_files:
        try:
            from ..services import plex

            # Show folder survives a nested-playlist delete; otherwise scan the root
            target = show_dir if show_dir.exists() else root
            plex.notify_library_changed(host_file_path=target, media_type=media, removed=True)
        except Exception:
            pass
    return {"ok": True, "delete_files": delete_files, **result}


@router.post("/sources/check-all")
def check_all_sources() -> dict:
    """Sonarr-style Update All / RSS Sync — refresh every enabled source (async)."""
    from ..db import SessionLocal

    def _run() -> None:
        db = SessionLocal()
        try:
            monitor.check_all_enabled(db)
            downloader.enqueue_wanted(db)
        except Exception as exc:  # noqa: BLE001
            try:
                from ..services import applog

                applog.log_error(f"Update All failed: {exc}", source="monitor")
            except Exception:
                pass
        finally:
            db.close()

    threading.Thread(target=_run, name="ytarr-check-all", daemon=True).start()
    return {"ok": True, "started": True, "async": True}


@router.post("/sources/{source_id}/check")
def check_now(source_id: int, db: Session = Depends(get_db)) -> dict:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    sid = source.id

    def _run() -> None:
        sdb = SessionLocal()
        try:
            src = sdb.get(MonitoredSource, sid)
            if not src:
                return
            monitor.check_source(sdb, src)
            downloader.enqueue_wanted(sdb)
        except Exception as exc:  # noqa: BLE001
            try:
                from ..services import applog

                applog.log_error(f"Refresh source {sid} failed: {exc}", source="monitor")
            except Exception:
                pass
        finally:
            sdb.close()

    from ..db import SessionLocal

    threading.Thread(target=_run, name=f"ytarr-check-{sid}", daemon=True).start()
    return {"ok": True, "source_id": sid, "async": True, "started": True}


@router.post("/sources/{source_id}/refresh-artwork", response_model=SourceOut)
def refresh_artwork(
    source_id: int,
    force: bool = True,
    db: Session = Depends(get_db),
) -> SourceOut:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        source = monitor.ensure_artwork(db, source, force=force)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _source_out(db, source)


@router.post("/sources/{source_id}/refresh-metadata", response_model=SourceOut)
def refresh_source_metadata(source_id: int, db: Session = Depends(get_db)) -> SourceOut:
    """Backfill the YouTube About text / subscriber count for an existing source."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        monitor.refresh_source_metadata(db, source)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _source_out(db, source)


@router.get("/sources/{source_id}/poster")
def source_poster(source_id: int, db: Session = Depends(get_db)):
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Poster not found")
    root = monitor._library_root_for(source).resolve()
    candidates: list[Path] = []
    if source.poster_path:
        candidates.append(Path(source.poster_path))
    candidates.append(root / source.folder_name / "poster.jpg")
    for path in candidates:
        try:
            resolved = path.resolve()
            if not path_policy.is_within(resolved, root):
                continue
        except OSError:
            continue
        if path.is_file():
            return FileResponse(path)
    raise HTTPException(status_code=404, detail="Poster not found")


def _apply_custom_poster(db: Session, source: MonitoredSource, data: bytes) -> SourceOut:
    try:
        source = monitor.set_custom_poster(db, source, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save the poster: {exc.strerror or exc}") from exc
    return _source_out(db, source)


@router.put("/sources/{source_id}/poster", response_model=SourceOut)
async def upload_poster(source_id: int, request: Request, db: Session = Depends(get_db)) -> SourceOut:
    """Use an uploaded image (raw request body) as this series' poster."""
    from starlette.concurrency import run_in_threadpool

    limit = images.MAX_UPLOAD_BYTES
    declared = request.headers.get("content-length") or ""
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="Images must be 10 MB or smaller")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise HTTPException(status_code=413, detail="Images must be 10 MB or smaller")

    def _save() -> SourceOut:
        source = db.get(MonitoredSource, source_id)
        if not source:
            raise HTTPException(status_code=404, detail="Source not found")
        return _apply_custom_poster(db, source, bytes(data))

    return await run_in_threadpool(_save)


@router.post("/sources/{source_id}/poster/choose", response_model=SourceOut)
def choose_poster(source_id: int, body: PosterChoiceIn, db: Session = Depends(get_db)) -> SourceOut:
    """Use the thumbnail of one of this series' videos as its poster."""
    import tempfile

    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    known = (
        db.query(Video.id)
        .filter(Video.source_id == source.id, Video.video_id == body.video_id)
        .first()
    )
    if not known:
        raise HTTPException(status_code=404, detail="That video is not part of this series")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "thumb.jpg"
        for size in ("maxresdefault", "hqdefault"):
            saved = ytdlp.download_image(f"https://i.ytimg.com/vi/{body.video_id}/{size}.jpg", dest)
            if saved:
                data = saved.read_bytes()
                if size == "hqdefault":
                    data = images.trim_letterbox(data)
                return _apply_custom_poster(db, source, data)
    raise HTTPException(status_code=502, detail="Could not download that thumbnail")


@router.delete("/sources/{source_id}/poster", response_model=SourceOut)
def reset_poster(source_id: int, db: Session = Depends(get_db)) -> SourceOut:
    """Drop a chosen poster and fetch the YouTube artwork again."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        source = monitor.reset_custom_poster(db, source)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _source_out(db, source)


@router.get("/sources/{source_id}/fanart")
def source_fanart(source_id: int, db: Session = Depends(get_db)):
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Fanart not found")
    root = monitor._library_root_for(source).resolve()
    path = None
    if source.fanart_path and Path(source.fanart_path).exists():
        path = source.fanart_path
    elif source.poster_path and Path(source.poster_path).exists():
        path = source.poster_path
    if not path:
        raise HTTPException(status_code=404, detail="Fanart not found")
    try:
        resolved = Path(path).resolve()
        if not path_policy.is_within(resolved, root):
            raise HTTPException(status_code=404, detail="Fanart not found")
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Fanart not found") from exc
    return FileResponse(path)


@router.get("/videos", response_model=list[VideoOut])
def list_videos(
    status: str | None = None,
    source_id: int | None = None,
    limit: int = 2000,
    db: Session = Depends(get_db),
) -> list[VideoOut]:
    # Always clamp — never allow uncapped dumps (limit=0 used to mean unlimited)
    q = db.query(Video).options(joinedload(Video.source))
    if status == "cutoff":
        # Quality-upgrade requeues (Sonarr Cutoff Unmet analogue)
        q = q.filter(Video.error.ilike("%Quality upgrade%")).filter(
            Video.status.in_(
                [
                    VideoStatus.WANTED.value,
                    VideoStatus.QUEUED.value,
                    VideoStatus.DOWNLOADING.value,
                    VideoStatus.FAILED.value,
                ]
            )
        )
    elif status:
        q = q.filter(Video.status == status)
    if source_id:
        q = q.filter(Video.source_id == source_id)
    q = q.order_by(Video.published_at.desc(), Video.id.desc())
    q = q.limit(max(1, min(int(limit or 2000), 5000)))
    rows = q.all()
    out: list[VideoOut] = []
    for v in rows:
        item = VideoOut.model_validate(v)
        # Display-only: do not commit label rewrites on GET (audit 0.1.6.47).
        title, err = downloader.blocked_row_display(v)
        if title:
            item.title = title
        if err is not None:
            item.error = err
        item.source_title = v.source.title if v.source else None
        out.append(item)
    return out


@router.post("/videos/{video_id}/retry", response_model=VideoOut)
def retry_video(video_id: int, db: Session = Depends(get_db)) -> VideoOut:
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    video.status = VideoStatus.WANTED.value
    video.error = None
    video.retry_count = 0
    db.add(video)
    db.commit()
    downloader.enqueue_wanted(db)
    db.refresh(video)
    item = VideoOut.model_validate(video)
    item.source_title = video.source.title if video.source else None
    return item


@router.post("/videos/{video_id}/ignore", response_model=VideoOut)
def ignore_video(video_id: int, db: Session = Depends(get_db)) -> VideoOut:
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    video.status = VideoStatus.IGNORED.value
    video.error = "Ignored"
    db.add(video)
    monitor.cancel_jobs_for_video(db, video, reason="Ignored")
    db.commit()
    db.refresh(video)
    item = VideoOut.model_validate(video)
    item.source_title = video.source.title if video.source else None
    return item


def _job_out(job: DownloadJob) -> DownloadJobOut:
    item = DownloadJobOut.model_validate(job)
    if job.video:
        item.video_title = job.video.title
        item.youtube_id = job.video.video_id
        item.source_title = job.video.source.title if job.video.source else None
    return item


@router.get("/queue", response_model=list[DownloadJobOut])
def list_queue(
    status: str | None = None,
    source_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
) -> list[DownloadJobOut]:
    """List download jobs.

    status:
      - omitted / all — recent jobs of any status
      - active — queued + downloading (Activity Queue tab)
      - history — completed + failed + cancelled (Activity History tab)
      - or a specific status / comma-separated list
    """
    limit = max(1, min(limit, 500))
    q = db.query(DownloadJob).options(
        joinedload(DownloadJob.video).joinedload(Video.source),
    )
    if source_id is not None:
        q = q.join(Video, DownloadJob.video_id == Video.id).filter(Video.source_id == source_id)
    if status and status not in {"all", "*"}:
        if status == "active":
            statuses = ["queued", "downloading"]
        elif status == "history":
            statuses = ["completed", "failed", "cancelled"]
        else:
            statuses = [s.strip() for s in status.split(",") if s.strip()]
        if statuses:
            q = q.filter(DownloadJob.status.in_(statuses))
    if status == "active":
        jobs = q.order_by(DownloadJob.id.asc()).limit(limit).all()
    else:
        jobs = q.order_by(DownloadJob.id.desc()).limit(limit).all()
    return [_job_out(job) for job in jobs]


_queue_kick_lock = threading.Lock()
_queue_kick_running = False


@router.post("/queue/process")
def process_queue() -> dict:
    """Kick the download worker without blocking the HTTP request.

    Downloads can take minutes; callers (Add New, etc.) must not wait on them.
    The APScheduler tick also runs this work every ~15s.
    """
    global _queue_kick_running
    with _queue_kick_lock:
        if _queue_kick_running:
            return {"ok": True, "started": False, "busy": True}
        _queue_kick_running = True

    def _run() -> None:
        global _queue_kick_running
        try:
            downloader.worker_tick()
        finally:
            with _queue_kick_lock:
                _queue_kick_running = False

    threading.Thread(
        target=_run,
        name="ytarr-queue-kick",
        daemon=True,
    ).start()
    return {"ok": True, "started": True}


@router.post("/queue/pause")
def pause_queue() -> dict:
    cfg = get_config()
    cfg.downloads_paused = True
    set_config(cfg)
    return {"ok": True, "downloads_paused": True}


@router.post("/queue/resume")
def resume_queue() -> dict:
    cfg = get_config()
    cfg.downloads_paused = False
    set_config(cfg)
    return {"ok": True, "downloads_paused": False}


@router.post("/queue/clear")
def clear_queue(
    ignore: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    """Panic stop: cancel queued jobs. With ignore=true, also Ignore all Wanted."""
    cfg = get_config()
    cfg.downloads_paused = True
    set_config(cfg)
    cancelled = downloader.cancel_all_queued(db)
    ignored = 0
    if ignore:
        ignored = int(monitor.ignore_wanted(db).get("ignored") or 0)
    return {
        "ok": True,
        "cancelled": cancelled,
        "ignored": ignored,
        "downloads_paused": True,
    }


@router.post("/queue/{job_id}/retry", response_model=DownloadJobOut)
def retry_queue_job(job_id: int, db: Session = Depends(get_db)) -> DownloadJobOut:
    job = db.get(DownloadJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    video = db.get(Video, job.video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    if job.status not in {"failed", "cancelled"}:
        raise HTTPException(status_code=400, detail="Only failed or cancelled jobs can be retried")
    video.status = VideoStatus.WANTED.value
    video.error = None
    video.retry_count = 0
    db.add(video)
    db.commit()
    downloader.enqueue_wanted(db)
    new_job = (
        db.query(DownloadJob)
        .filter(DownloadJob.video_id == video.id, DownloadJob.status == "queued")
        .order_by(DownloadJob.id.desc())
        .first()
    )
    if not new_job:
        raise HTTPException(status_code=500, detail="Failed to enqueue retry job")
    return _job_out(new_job)


@router.post("/queue/{job_id}/cancel", response_model=DownloadJobOut)
def cancel_queue_job(job_id: int, db: Session = Depends(get_db)) -> DownloadJobOut:
    """Cancel a queued or in-progress download and stop yt-dlp if it is running."""
    job = db.get(DownloadJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status not in {"queued", "downloading"}:
        raise HTTPException(status_code=400, detail="Only queued or downloading jobs can be cancelled")
    video = db.get(Video, job.video_id)
    job.status = "cancelled"
    job.finished_at = datetime.utcnow()
    job.error = "Cancelled"
    db.add(job)
    if video:
        video.status = VideoStatus.WANTED.value
        video.error = None
        db.add(video)
    db.commit()
    db.refresh(job)
    downloader.cancel_job_process(job_id)
    return _job_out(job)


@router.get("/rename/preview", response_model=RenamePreviewOut)
def rename_preview(
    source_id: int | None = None,
    db: Session = Depends(get_db),
) -> RenamePreviewOut:
    plans = rename.preview_renames(db, source_id=source_id)
    items = [
        RenameItemOut(
            video_db_id=p.video_db_id,
            youtube_id=p.youtube_id,
            title=p.title,
            source_title=p.source_title,
            current_path=p.current_path,
            new_path=p.new_path,
            needs_rename=p.needs_rename,
            reason=p.reason,
        )
        for p in plans
    ]
    return RenamePreviewOut(
        items=items,
        needs_rename_count=sum(1 for i in items if i.needs_rename),
    )


@router.post("/rename/apply", response_model=RenameApplyOut)
def rename_apply(body: RenameApplyIn, db: Session = Depends(get_db)) -> RenameApplyOut:
    result = rename.apply_renames(
        db,
        source_id=body.source_id,
        video_ids=body.video_ids,
    )
    _notify_renamed_folders(result)
    return RenameApplyOut(**{k: result[k] for k in ("renamed", "skipped", "planned", "errors")})


def _notify_renamed_folders(result: dict) -> None:
    """Path-scoped Plex scans for folders a rename touched (old + new locations)."""
    if not result.get("renamed"):
        return
    try:
        from ..services import plex

        for folder, media in result.get("folders") or []:
            plex.notify_library_changed(host_file_path=Path(folder), media_type=media, removed=True)
    except Exception:
        pass


@router.get("/sources/{source_id}/renumber/preview", response_model=RenumberPreviewOut)
def renumber_preview(source_id: int, db: Session = Depends(get_db)) -> RenumberPreviewOut:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    items = [
        RenumberItemOut(
            video_db_id=v.id,
            youtube_id=v.video_id,
            title=v.title,
            published_at=v.published_at,
            status=v.status,
            old_episode=old,
            new_episode=new,
            downloaded=v.status == VideoStatus.DOWNLOADED.value,
        )
        for v, old, new in monitor.plan_renumber(db, source)
    ]
    changed = [i for i in items if i.old_episode != i.new_episode]
    return RenumberPreviewOut(
        source_id=source.id,
        items=items,
        changed_count=len(changed),
        downloaded_changed_count=sum(1 for i in changed if i.downloaded),
    )


@router.post("/sources/{source_id}/renumber")
def renumber_apply(source_id: int, db: Session = Depends(get_db)) -> dict:
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    result = monitor.apply_renumber(db, source)
    _notify_renamed_folders(result)
    result.pop("folders", None)
    return {"ok": True, **result}


@router.post("/sources/{source_id}/refresh-dates")
def refresh_dates(source_id: int, db: Session = Depends(get_db)) -> dict:
    """Fetch exact upload dates for downloaded episodes (background)."""
    from ..db import SessionLocal

    if not db.get(MonitoredSource, source_id):
        raise HTTPException(status_code=404, detail="Source not found")

    def _run() -> None:
        s = SessionLocal()
        try:
            row = s.get(MonitoredSource, source_id)
            if row is not None:
                monitor.refresh_exact_dates(s, row)
        except Exception:
            s.rollback()
        finally:
            s.close()

    threading.Thread(target=_run, name=f"ytarr-dates-{source_id}", daemon=True).start()
    return {"ok": True, "started": True}


@router.get("/watch-rules/preview", response_model=WatchRulesOut)
def watch_rules_preview(source_id: int | None = None, db: Session = Depends(get_db)) -> WatchRulesOut:
    from ..services import watch

    return WatchRulesOut(**watch.apply(db, dry_run=True, source_id=source_id))


@router.post("/watch-rules/apply", response_model=WatchRulesOut)
def watch_rules_apply(source_id: int | None = None, db: Session = Depends(get_db)) -> WatchRulesOut:
    from ..services import watch

    return WatchRulesOut(**watch.apply(db, dry_run=False, source_id=source_id))


@router.get("/naming/preview", response_model=NamingPreviewOut)
def naming_preview(source_id: int | None = None, db: Session = Depends(get_db)) -> NamingPreviewOut:
    """Final Plex filenames as ytarr will write them (for Settings / series pages)."""
    cfg = get_config()
    source = db.get(MonitoredSource, source_id) if source_id else None
    show = rename.show_folder_name(source) if source else "Channel Name"
    season = rename.season_number_for(source) if source else 1
    ext = "mp4" if (cfg.video_container or "") == "mp4" or cfg.video_codec == "h264" else "mkv"
    root = Path(cfg.library_root)
    music_root = Path(cfg.music_library_root)
    base = root / show / f"Season {season:02d}"
    album = "Singles/" if cfg.music_album_folders else ""
    return NamingPreviewOut(
        example=str(base / f"{show} - S{season:02d}E07 - Episode Title [dQw4w9WgXcQ].{ext}"),
        date_example=str(base / f"{show} - 2024-03-15 - Episode Title [dQw4w9WgXcQ].{ext}"),
        music_example=str(music_root / f"Artist Name/{album}Track Title.m4a"),
    )


@router.get("/connect/plex/health")
def plex_health() -> dict:
    from ..services import plex

    return {"warnings": plex.health_warnings()}


@router.post("/connect/plex/sync")
def plex_sync() -> dict:
    """Push metadata to Plex + pull watch state now (background)."""
    from ..services import plex_metadata

    threading.Thread(target=plex_metadata.sync_section, name="ytarr-plex-sync", daemon=True).start()
    return {"ok": True, "started": True}


@router.get("/connect/plex/sections")
def plex_sections(
    plex_url: str | None = None,
    plex_token: str | None = None,
) -> dict:
    from ..services import plex

    try:
        sections = plex.list_sections(plex_url=plex_url, plex_token=plex_token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"sections": sections}


@router.post("/connect/plex/test")
def plex_test(body: PlexProbeIn | None = None) -> dict:
    from ..services import plex

    body = body or PlexProbeIn()
    return plex.test_connection(plex_url=body.plex_url, plex_token=body.plex_token)


@router.post("/connect/plex/sections")
def plex_sections_probe(body: PlexProbeIn | None = None) -> dict:
    """List sections using draft form credentials (does not persist settings)."""
    from ..services import plex

    body = body or PlexProbeIn()
    try:
        sections = plex.list_sections(plex_url=body.plex_url, plex_token=body.plex_token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"sections": sections}


@router.post("/connect/plex/refresh")
def plex_refresh(media_type: str = "video", path: str | None = None) -> dict:
    from ..services import plex

    cfg = get_config()
    sid = (
        (cfg.plex_music_section_id if media_type == "audio" else cfg.plex_video_section_id)
        or ""
    ).strip()
    if not sid:
        raise HTTPException(status_code=400, detail="Configure a Plex section id first")
    return plex.refresh_section(sid, path=path)


@router.get("/system/tasks")
def system_tasks() -> dict:
    return {"tasks": scheduler.list_tasks()}


@router.post("/system/tasks/{task_id}/run")
def run_system_task(task_id: str) -> dict:
    """Kick a system task in the background so the HTTP worker is not blocked."""
    from ..db import SessionLocal

    known = {"monitor", "downloads", "ytdlp_update"}
    if task_id not in known:
        raise HTTPException(status_code=404, detail="Unknown task")

    def _run() -> None:
        try:
            if task_id == "monitor":
                db = SessionLocal()
                try:
                    monitor.check_all_enabled(db)
                    downloader.enqueue_wanted(db)
                finally:
                    db.close()
            elif task_id == "downloads":
                downloader.worker_tick()
            elif task_id == "ytdlp_update":
                from ..services import ytdlp_update

                ytdlp_update.maybe_update_ytdlp(force=True)
        except Exception as exc:  # noqa: BLE001
            try:
                from ..services import applog

                applog.log_error(f"System task {task_id} failed: {exc}", source="tasks")
            except Exception:
                pass

    threading.Thread(target=_run, name=f"ytarr-task-{task_id}", daemon=True).start()
    return {"ok": True, "started": task_id, "async": True}


@router.get("/system/backup")
def list_system_backups() -> dict:
    from ..services import backup

    return {"backups": backup.list_backups()}


@router.post("/system/backup")
def create_system_backup() -> dict:
    from ..services import backup

    return backup.create_backup()


@router.post("/system/backup/restore")
def restore_system_backup(name: str) -> dict:
    from ..services import backup

    try:
        return backup.restore_backup(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=400, detail=f"Backup rejected: {exc}") from exc


@router.get("/system/updates")
def system_updates() -> dict:
    from ..version import app_version

    ok, version, err = ytdlp.get_version()
    return {
        "app_version": app_version(),
        "ytdlp_ok": ok,
        "ytdlp_version": version,
        "ytdlp_error": err,
        "note": "yt-dlp/ffmpeg auto-update every 24h; use Run update to refresh now.",
    }


@router.post("/system/updates/ytdlp")
def trigger_ytdlp_update() -> dict:
    from ..services import ytdlp_update

    return ytdlp_update.maybe_update_ytdlp()


@router.get("/calendar")
def calendar_events(
    start: str | None = None,
    end: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Episodes with publish dates in range (monitored sources)."""
    from datetime import timedelta

    now = datetime.utcnow()
    try:
        def _parse(raw: str | None, default: datetime) -> datetime:
            if not raw:
                return default
            text = raw.strip().replace("Z", "+00:00")
            return datetime.fromisoformat(text).replace(tzinfo=None)

        start_dt = _parse(start, now - timedelta(days=14))
        end_dt = _parse(end, now + timedelta(days=30))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid start/end") from exc
    q = (
        db.query(Video)
        .options(joinedload(Video.source))
        .join(MonitoredSource)
        .filter(Video.published_at.isnot(None))
        .filter(Video.published_at >= start_dt)
        .filter(Video.published_at <= end_dt)
        .order_by(Video.published_at.asc())
        .limit(500)
    )
    events = []
    for v in q.all():
        events.append(
            {
                "id": v.id,
                "title": v.title,
                "video_id": v.video_id,
                "status": v.status,
                "published_at": v.published_at.isoformat() if v.published_at else None,
                "source_id": v.source_id,
                "source_title": v.source.title if v.source else None,
            }
        )
    return {"events": events, "start": start_dt.isoformat(), "end": end_dt.isoformat()}


@router.get("/blocklist")
def blocklist(limit: int = 200, db: Session = Depends(get_db)) -> dict:
    limit = max(1, min(int(limit), 500))
    rows = (
        db.query(Video)
        .options(joinedload(Video.source))
        .filter(Video.status == VideoStatus.IGNORED.value)
        .order_by(Video.updated_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "items": [
            {
                "id": v.id,
                "title": v.title,
                "video_id": v.video_id,
                "error": v.error,
                "source_id": v.source_id,
                "source_title": v.source.title if v.source else None,
                "updated_at": v.updated_at.isoformat() if v.updated_at else None,
            }
            for v in rows
        ]
    }


@router.delete("/blocklist/{video_id}")
def unblock_video(video_id: int, db: Session = Depends(get_db)) -> dict:
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Not found")
    video.status = VideoStatus.SEEN.value
    video.error = None
    db.add(video)
    db.commit()
    return {"ok": True}


@router.get("/import/scan")
def import_scan(limit: int = 200, db: Session = Depends(get_db)) -> dict:
    from ..services import manual_import

    return {"items": manual_import.scan_orphans(db, limit=limit)}


@router.post("/import/apply")
def import_apply(body: dict, db: Session = Depends(get_db)) -> dict:
    from ..services import manual_import, plex

    items = body.get("items") or []
    source_id = body.get("source_id")
    result = manual_import.import_files(db, items, source_id=source_id)
    music_root = Path(get_config().music_library_root).resolve()
    for folder in result.get("folders") or []:
        try:
            media = "audio" if Path(folder).resolve().is_relative_to(music_root) else "video"
            plex.notify_library_changed(host_file_path=Path(folder), media_type=media)
        except Exception:
            pass
    return result


@router.get("/sources/{source_id}/interactive-search")
def interactive_search(
    source_id: int,
    q: str | None = None,
    limit: int = 20,
    db: Session = Depends(get_db),
) -> dict:
    """Search YouTube for episodes related to this source (Arr Interactive Search)."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    query = (q or source.title or "").strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Query too short")
    try:
        hits = ytdlp.search_youtube(query, kind="video", limit=limit)
    except ytdlp.YtDlpError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    known = {
        v.video_id: v.status
        for v in db.query(Video).filter(Video.source_id == source_id).all()
    }
    results = []
    for h in hits:
        vid = h.id or ""
        results.append(
            {
                **h.__dict__,
                "in_library": vid in known,
                "library_status": known.get(vid),
            }
        )
    return {"query": query, "results": results}


@router.post("/sources/{source_id}/interactive-search/grab")
def grab_interactive_result(
    source_id: int,
    body: dict,
    db: Session = Depends(get_db),
) -> dict:
    """Queue a YouTube video from Interactive Search under this series (Arr Grab)."""
    source = db.get(MonitoredSource, source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    video_id = str(body.get("video_id") or body.get("id") or "").strip()
    title = str(body.get("title") or "Untitled").strip() or "Untitled"
    if not video_id:
        raise HTTPException(status_code=400, detail="video_id required")
    existing = (
        db.query(Video)
        .filter(Video.source_id == source_id, Video.video_id == video_id)
        .one_or_none()
    )
    if existing:
        if existing.status == VideoStatus.DOWNLOADED.value and existing.file_path:
            return {
                "ok": True,
                "already": True,
                "video_id": existing.id,
                "status": existing.status,
                "message": "Already downloaded for this series",
            }
        existing.status = VideoStatus.WANTED.value
        existing.error = None
        existing.retry_count = 0
        if title and title != "Untitled":
            existing.title = title[:512]
        db.add(existing)
        video = existing
        created = False
    else:
        video = Video(
            source_id=source.id,
            video_id=video_id,
            title=title[:512],
            status=VideoStatus.WANTED.value,
        )
        db.add(video)
        created = True
    db.commit()
    db.refresh(video)
    downloader.enqueue_wanted(db)
    try:
        from ..services import notify

        notify.on_grab(title=video.title, video_id=video.video_id, source_title=source.title)
    except Exception:
        pass
    return {
        "ok": True,
        "created": created,
        "video_id": video.id,
        "youtube_id": video.video_id,
        "status": video.status,
        "message": "Queued for download",
    }


@router.get("/tags")
def list_tags(db: Session = Depends(get_db)) -> dict:
    tags: dict[str, int] = {}
    for (raw,) in db.query(MonitoredSource.tags).all():
        for part in str(raw or "").split(","):
            p = part.strip()
            if p:
                tags[p] = tags.get(p, 0) + 1
    return {
        "tags": sorted(tags.keys(), key=str.lower),
        "counts": {k: tags[k] for k in sorted(tags.keys(), key=str.lower)},
    }


@router.post("/tags/rename")
def rename_tag(body: dict, db: Session = Depends(get_db)) -> dict:
    old = str(body.get("from") or body.get("old") or "").strip()
    new = str(body.get("to") or body.get("new") or "").strip()
    if not old or not new:
        raise HTTPException(status_code=400, detail="from and to required")
    if old.lower() == new.lower() and old != new:
        # case-only rename — still apply
        pass
    elif old.lower() == new.lower():
        return {"ok": True, "updated": 0}
    updated = 0
    for source in db.query(MonitoredSource).all():
        parts = [p.strip() for p in str(source.tags or "").split(",") if p.strip()]
        if not any(p.lower() == old.lower() for p in parts):
            continue
        next_parts: list[str] = []
        seen: set[str] = set()
        for p in parts:
            label = new if p.lower() == old.lower() else p
            key = label.lower()
            if key in seen:
                continue
            seen.add(key)
            next_parts.append(label)
        source.tags = ", ".join(next_parts)
        db.add(source)
        updated += 1
    db.commit()
    return {"ok": True, "updated": updated, "from": old, "to": new}


@router.delete("/tags/{tag_name}")
def delete_tag(tag_name: str, db: Session = Depends(get_db)) -> dict:
    target = (tag_name or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="tag required")
    updated = 0
    for source in db.query(MonitoredSource).all():
        parts = [p.strip() for p in str(source.tags or "").split(",") if p.strip()]
        next_parts = [p for p in parts if p.lower() != target.lower()]
        if len(next_parts) == len(parts):
            continue
        source.tags = ", ".join(next_parts)
        db.add(source)
        updated += 1
    db.commit()
    return {"ok": True, "updated": updated, "tag": target}
