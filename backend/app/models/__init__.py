from __future__ import annotations

from datetime import datetime
from enum import Enum

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base


class VideoStatus(str, Enum):
    WANTED = "wanted"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    DOWNLOADED = "downloaded"
    FAILED = "failed"
    IGNORED = "ignored"
    SEEN = "seen"


class MonitoredSource(Base):
    __tablename__ = "monitored_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="Unknown")
    yt_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="channel")
    # YouTube About text. NULL = never fetched; "" = fetched, channel has none.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    subscriber_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    monitor_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="new")
    # Empty = inherit Settings default_quality
    quality: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    # video = muxed A/V into library_root; audio = extract to music_library_root
    media_type: Mapped[str] = mapped_column(String(16), nullable=False, default="video")
    folder_name: Mapped[str] = mapped_column(String(512), nullable=False, default="Unknown")
    poster_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    fanart_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Playlist seasons nest under their channel in the library (Sonarr-style).
    parent_source_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("monitored_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Comma-separated labels (Arr Tags)
    tags: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # Plex Home Videos: channel Uploads = 1; nested playlists = 2, 3, …
    season_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # episode = "Show - S01E05 - Title"; date = "Show - 2024-03-15 - Title" (Plex date-based)
    naming_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="episode")
    # Empty = inherit Settings
    video_codec: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    container: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    # "" inherit | on | off
    subtitles: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    # Watch rules (0 = off). Deleted episodes become Ignored.
    delete_watched_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    keep_last: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Comma-separated title words that skip / are required for automatic downloads
    skip_title_keywords: Mapped[str] = mapped_column(Text, nullable=False, default="")
    require_title_keywords: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # A poster the user picked; artwork refreshes leave it alone
    custom_poster: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    poster_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    initialized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    videos: Mapped[list[Video]] = relationship(
        "Video", back_populates="source", cascade="all, delete-orphan"
    )


class Video(Base):
    __tablename__ = "videos"
    # Same YouTube id may appear under channel Uploads and a playlist season
    __table_args__ = (
        UniqueConstraint("source_id", "video_id", name="uq_videos_source_video"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("monitored_sources.id", ondelete="CASCADE"))
    video_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="Untitled")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Playlist order (or channel uploads oldest→newest) for SxxExx
    episode_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=VideoStatus.SEEN.value)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Auto-retry attempts for transient FAILED downloads (manual Retry resets to 0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # True once published_at comes from the real upload_date (not "3 months ago")
    published_exact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    watched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    watched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    plex_rating_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    source: Mapped[MonitoredSource] = relationship("MonitoredSource", back_populates="videos")
    jobs: Mapped[list[DownloadJob]] = relationship(
        "DownloadJob", back_populates="video", cascade="all, delete-orphan"
    )


class DownloadJob(Base):
    __tablename__ = "download_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)

    video: Mapped[Video] = relationship("Video", back_populates="jobs")
