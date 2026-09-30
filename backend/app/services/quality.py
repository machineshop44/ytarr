"""Named download quality presets → yt-dlp format selectors."""

from __future__ import annotations

QUALITY_PRESETS: dict[str, str] = {
    "best": "bv*+ba/b",
    "2160p": "bv*[height<=2160]+ba/b[height<=2160]/b",
    "1440p": "bv*[height<=1440]+ba/b[height<=1440]/b",
    "1080p": "bv*[height<=1080]+ba/b[height<=1080]/b",
    "720p": "bv*[height<=720]+ba/b[height<=720]/b",
    "480p": "bv*[height<=480]+ba/b[height<=480]/b",
    "worst": "wv*+wa/w",
}

# YouTube has no lossless audio: its best stream is ~130-160 kbps Opus, plus ~128 kbps AAC.
#   best = best stream (usually Opus) decoded once to FLAC: bit-exact, no second lossy encode
#   aac  = the AAC stream copied into .m4a untouched (~128 kbps floor, smallest files)
AUDIO_QUALITY_PRESETS: dict[str, str] = {
    "best": "ba/b",
    "aac": "ba[acodec^=mp4a]/ba[ext=m4a]/ba/b",
}

# yt-dlp --audio-format per preset; custom selectors keep the previous m4a behaviour.
AUDIO_FORMATS: dict[str, str] = {
    "best": "flac",
    "aac": "m4a",
    "custom": "m4a",
}

# Removed bitrate presets (re-encoding YouTube audio upward adds size, not quality)
_LEGACY_AUDIO = {"320k": "aac", "192k": "aac", "128k": "aac", "64k": "aac", "worst": "aac"}

VIDEO_QUALITY_IDS = (*QUALITY_PRESETS.keys(), "custom")
AUDIO_QUALITY_IDS = (*AUDIO_QUALITY_PRESETS.keys(), "custom")
QUALITY_IDS = tuple(dict.fromkeys((*VIDEO_QUALITY_IDS, *AUDIO_QUALITY_IDS, *_LEGACY_AUDIO)))


def normalize_quality(quality: str | None, *, media_type: str = "video") -> str:
    q = (quality or "").strip().lower() or "best"
    audio = (media_type or "video").strip().lower() == "audio"
    if audio:
        if q in _LEGACY_AUDIO:
            return _LEGACY_AUDIO[q]
        if q in AUDIO_QUALITY_IDS:
            return q
        # Legacy video preset on a music source → best audio
        if q in VIDEO_QUALITY_IDS:
            return "best"
        return "best"
    if q in VIDEO_QUALITY_IDS:
        return q
    if q in AUDIO_QUALITY_PRESETS:
        return "best"
    return "best"


def resolve_audio_format(
    quality: str | None,
    *,
    default_quality: str = "best",
) -> str:
    """yt-dlp --audio-format for music extracts (flac or m4a)."""
    q = (quality or "").strip().lower() or default_quality
    return AUDIO_FORMATS.get(normalize_quality(q, media_type="audio"), "m4a")


def resolve_format_selector(
    quality: str | None,
    *,
    default_quality: str = "best",
    custom_format: str = "bv*+ba/b",
    media_type: str = "video",
    default_music_quality: str = "best",
) -> str:
    """Resolve a source quality (or empty = default) to a yt-dlp -f string."""
    audio = (media_type or "video").strip().lower() == "audio"
    q = (quality or "").strip().lower()
    if not q:
        q = normalize_quality(
            default_music_quality if audio else default_quality,
            media_type=media_type,
        )
    else:
        q = normalize_quality(q, media_type=media_type)

    if q == "custom":
        fmt = (custom_format or "").strip() or ("ba/b" if audio else "bv*+ba/b")
        return fmt
    if audio:
        return AUDIO_QUALITY_PRESETS.get(q, "ba/b")
    return QUALITY_PRESETS.get(q, QUALITY_PRESETS["best"])


VIDEO_CODEC_IDS = ("av1", "h264", "any")
CONTAINER_IDS = ("mkv", "mp4")

# Resolution and frame rate stay ahead of codec so a preference never drops to a
# lower resolution just to get the preferred codec. yt-dlp's vcodec ranking below
# the preferred value is av01 > vp9.2 > vp9 > h265 > h264 (best compression first).
_CODEC_SORT: dict[str, str] = {
    "av1": "res,fps,vcodec:av01",
    "h264": "res,fps,vcodec:h264,acodec:m4a",
}


def normalize_video_codec(codec: str | None) -> str:
    c = (codec or "").strip().lower()
    return c if c in VIDEO_CODEC_IDS else "av1"


def video_codec_sort(codec: str | None) -> str | None:
    """yt-dlp -S value for the preferred codec, or None for yt-dlp defaults."""
    return _CODEC_SORT.get(normalize_video_codec(codec))


def resolve_container(container: str | None, codec: str | None) -> str:
    c = (container or "").strip().lower()
    if c in CONTAINER_IDS:
        return c
    # H.264 + AAC is the direct-play-friendly MP4 combo; AV1/VP9 + Opus prefer MKV.
    return "mp4" if normalize_video_codec(codec) == "h264" else "mkv"
