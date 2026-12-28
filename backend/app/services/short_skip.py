"""Skip short video uploads (clips / Shorts) when the setting is on."""
from __future__ import annotations

from ..config import get_config

DEFAULT_MIN_SECONDS = 120


def min_duration_seconds(cfg=None) -> int:
    cfg = cfg or get_config()
    try:
        value = int(getattr(cfg, "min_video_duration_seconds", DEFAULT_MIN_SECONDS) or DEFAULT_MIN_SECONDS)
    except (TypeError, ValueError):
        value = DEFAULT_MIN_SECONDS
    return max(1, min(value, 3600))


def skip_enabled(cfg=None) -> bool:
    cfg = cfg or get_config()
    return bool(getattr(cfg, "skip_short_videos", True))


def is_short_video(
    duration: int | None,
    *,
    media_type: str = "video",
    cfg=None,
) -> bool:
    """True when a video upload is shorter than the configured minimum.

    Music sources are never skipped. Unknown duration is not treated as short;
    the download path probes duration before fetching the file.
    """
    if (media_type or "video").strip().lower() == "audio":
        return False
    if not skip_enabled(cfg):
        return False
    if duration is None:
        return False
    try:
        seconds = int(duration)
    except (TypeError, ValueError):
        return False
    return 0 < seconds < min_duration_seconds(cfg)


def skip_reason(duration: int | None, cfg=None) -> str:
    seconds = min_duration_seconds(cfg)
    shown = int(duration) if isinstance(duration, (int, float)) else "?"
    return f"Skipped — shorter than {seconds}s ({shown}s)"
