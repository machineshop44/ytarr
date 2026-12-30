import { type ChangeEvent, type FormEvent, useEffect, useState } from "react";
import { api, setApiKey, type Settings, type WatchRulesResult } from "../api";
import { FolderInput } from "../components/FolderPicker";
import { copyText } from "../components/Toasts";
import {
  DEFAULT_MUSIC_QUALITY_OPTIONS,
  DEFAULT_QUALITY_OPTIONS,
  coerceQualityForMedia,
} from "../qualityOptions";
import { applyTheme, getStoredTheme, THEME_OPTIONS, type ThemeId } from "../theme";

const empty: Settings = {
  host: "0.0.0.0",
  port: 8199,
  data_dir: "",
  library_root: "",
  music_library_root: "",
  ytdlp_path: "yt-dlp",
  ffmpeg_path: "",
  ytdlp_cookies_path: "",
  ytdlp_cookies_from_browser: "",
  default_quality: "1080p",
  default_music_quality: "best",
  video_codec: "av1",
  video_container: "",
  embed_metadata: true,
  embed_chapters: true,
  write_episode_thumbnails: true,
  write_subtitles: false,
  subtitle_langs: "en.*",
  auto_subtitles: false,
  set_file_mtime: true,
  hardlink_twins: true,
  write_nfo: false,
  music_album_folders: false,
  format: "bv*+ba/b",
  music_format: "ba/b",
  output_template: "",
  music_output_template: "",
  poll_interval_minutes: 30,
  concurrent_downloads: 1,
  skip_short_videos: true,
  min_video_duration_seconds: 120,
  downloads_paused: false,
  nocheck_certificates: false,
  sponsorblock_remove: false,
  sponsorblock_mark: false,
  sponsorblock_categories_video: "sponsor,selfpromo,interaction,intro,outro",
  sponsorblock_categories_music:
    "music_offtopic,sponsor,selfpromo,interaction,intro,outro",
  path_mappings: [],
  plex_enabled: false,
  plex_url: "http://127.0.0.1:32400",
  plex_token: "",
  plex_video_section_id: "",
  plex_music_section_id: "",
  plex_refresh_debounce_seconds: 45,
  plex_push_metadata: true,
  plex_empty_trash: false,
  plex_watch_sync: true,
  connect_webhook_url: "",
  connect_on_download: true,
  connect_on_failure: true,
  connect_on_grab: false,
  api_key: "",
  api_auth_required: true,
  authentication_method: "forms",
  username: "",
  has_password: false,
  trusted_proxies: ["127.0.0.1", "::1"],
  cors_allowed_origins: [],
};

export type SettingsSection =
  | "mediamanagement"
  | "quality"
  | "downloadclients"
  | "connect"
  | "general";

const SECTION_TITLES: Record<SettingsSection, { title: string; blurb: string }> = {
  mediamanagement: {
    title: "Media Management",
    blurb: "Library folders and naming templates — Sonarr/Lidarr Media Management for YouTube.",
  },
  quality: {
    title: "Quality",
    blurb: "Default video resolution and music bitrate for new adds (overridable per source).",
  },
  downloadclients: {
    title: "Download Clients",
    blurb: "Built-in yt-dlp client — YouTube cookies, paths, and concurrency.",
  },
  connect: {
    title: "Connect",
    blurb: "Plex library refresh after import (Arr Connect) and optional Discord/webhook notifications.",
  },
  general: {
    title: "General",
    blurb: "Host, API key for mobile hubs, poll interval, and network options.",
  },
};

type SettingsPageProps = {
  section?: SettingsSection;
};

export function SettingsPage({ section = "mediamanagement" }: SettingsPageProps) {
  const [form, setForm] = useState<Settings>(empty);
  const [newPassword, setNewPassword] = useState("");
  const [theme, setTheme] = useState<ThemeId>(() => getStoredTheme());
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [plexSections, setPlexSections] = useState<
    { id: string; title: string; type: string; locations?: string[] }[]
  >([]);
  const [naming, setNaming] = useState<{
    example: string;
    date_example: string;
    music_example: string;
  } | null>(null);
  const [plexWarnings, setPlexWarnings] = useState<string[] | null>(null);
  const [watchPreview, setWatchPreview] = useState<WatchRulesResult | null>(null);
  const [ytCookies, setYtCookies] = useState<{
    signed_in: boolean;
    path: string;
    managed_path: string;
    bytes: number;
    mtime: string | null;
    cookies_from_browser: string | null;
  } | null>(null);
  const [ytPaste, setYtPaste] = useState("");
  const [showAdvancedCookies, setShowAdvancedCookies] = useState(false);
  const [hub, setHub] = useState<{ local: string; network: string[] } | null>(null);
  const meta = SECTION_TITLES[section];

  const refreshYtCookies = () =>
    api
      .youtubeCookiesStatus()
      .then(setYtCookies)
      .catch(() => setYtCookies(null));

  useEffect(() => {
    void api
      .settings()
      .then((s) => {
        setForm(s);
        if (s.api_key) setApiKey(s.api_key);
      })
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  useEffect(() => {
    if (section === "mediamanagement") {
      void api.namingPreview().then(setNaming).catch(() => setNaming(null));
    }
    if (section === "connect") {
      void api
        .plexHealth()
        .then((r) => setPlexWarnings(r.warnings))
        .catch(() => setPlexWarnings(null));
    }
    if (section === "downloadclients") {
      void refreshYtCookies();
    }
    if (section === "general") {
      void api.hubAddresses().then(setHub).catch(() => setHub(null));
    }
  }, [section]);

  const toggle = (key: keyof Settings, title: string, hint: string) => (
    <label className="mode-option" style={{ marginBottom: "0.75rem" }}>
      <input
        type="checkbox"
        checked={Boolean(form[key])}
        onChange={(e) => setForm((prev) => ({ ...prev, [key]: e.target.checked }))}
      />
      <span>
        <strong>{title}</strong>
        <small>{hint}</small>
      </span>
    </label>
  );

  const runBusy = (fn: () => Promise<void>) => {
    void (async () => {
      setBusy(true);
      setError(null);
      setMessage(null);
      try {
        await fn();
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
      }
    })();
  };

  const onRegenerateKey = async () => {
    if (
      !window.confirm(
        "Generate a new API key? Mobile hubs using the old key will stop working until you update them.",
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const saved = await api.regenerateApiKey();
      setForm(saved);
      setApiKey(saved.api_key);
      setMessage("New API key generated — update your mobile hub.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const onCopyKey = () => copyText(form.api_key || "", "API key");
  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const payload: Partial<Settings> & { password?: string } = { ...form };
      let host = String(payload.host ?? "").trim();
      while (host.endsWith(".")) host = host.slice(0, -1).trimEnd();
      payload.host = host || "127.0.0.1";
      if (newPassword.trim()) payload.password = newPassword.trim();
      const browser = String(payload.ytdlp_cookies_from_browser || "")
        .trim()
        .toLowerCase();
      const cookiesPath = String(payload.ytdlp_cookies_path || "").trim();
      if (["chrome", "edge", "brave", "chromium"].includes(browser) && !cookiesPath) {
        const ok = window.confirm(
          `${browser} cookies-from-browser often fails on Windows while the browser is open ` +
            `(locked cookie DB) or with App-Bound encryption.\n\n` +
            `Prefer: Cookies file = Netscape cookies.txt, and Cookies from browser = Off.\n\n` +
            `Save anyway?`,
        );
        if (!ok) {
          setBusy(false);
          return;
        }
      }
      const saved = await api.updateSettings(payload);
      setForm(saved);
      setNewPassword("");
      if (saved.api_key) setApiKey(saved.api_key);
      if (saved.restart_required) {
        setMessage(
          `Settings saved to ${saved.config_path || "config.yaml"}. ` +
            `Bind change requires a restart: tray → Restart. ` +
            `Until then netstat still shows the old listen address ` +
            `(${saved.listen_host ?? "?"}:${saved.listen_port ?? "?"}), not ${saved.host}:${saved.port}.`,
        );
        window.alert(
          "Bind address / port was saved, but ytarr must restart for LAN/WAN access.\n\n" +
            "Tray icon → Restart (closing the browser tab is not enough).\n\n" +
            `After restart, netstat should show 0.0.0.0:${saved.port} (not 127.0.0.1).`,
        );
      } else {
        setMessage(
          saved.config_path
            ? `Settings saved (${saved.config_path}).`
            : "Settings saved.",
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const set =
    (key: keyof Settings) =>
    (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
      const value = e.target.value;
      setForm((prev) => ({
        ...prev,
        [key]:
          key === "port" ||
          key === "poll_interval_minutes" ||
          key === "concurrent_downloads" ||
          key === "min_video_duration_seconds" ||
          key === "plex_refresh_debounce_seconds"
            ? (() => {
                if (value === "") return prev[key];
                const n = Number(value);
                return Number.isFinite(n) ? n : prev[key];
              })()
            : value,
      }));
    };

  return (
    <>
      <div className="page-header">
        <div>
          <h1>{meta.title}</h1>
          <p>{meta.blurb}</p>
        </div>
      </div>

      {error && <div className="error">{error}</div>}
      {message && <div className="success">{message}</div>}

      <form className="panel" onSubmit={onSubmit}>
        {section === "mediamanagement" && (
          <>
            <div className="field">
              <label htmlFor="library_root">Video library root</label>
              <FolderInput
                id="library_root"
                title="Video library root"
                value={form.library_root}
                onChange={(v) => setForm((p) => ({ ...p, library_root: v }))}
              />
            </div>
            <div className="field">
              <label htmlFor="music_library_root">Music library root</label>
              <FolderInput
                id="music_library_root"
                title="Music library root"
                value={form.music_library_root}
                onChange={(v) => setForm((p) => ({ ...p, music_library_root: v }))}
                placeholder="music"
              />
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                Used when Media type is <strong>Music (audio)</strong> — extracts audio (m4a).
              </p>
            </div>
            <h3>Final file names</h3>
            {naming ? (
              <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
                <p className="muted" style={{ margin: "0 0 0.35rem" }}>Episode numbering (default)</p>
                <p className="mono" style={{ margin: "0 0 0.75rem", wordBreak: "break-all" }}>
                  {naming.example}
                </p>
                <p className="muted" style={{ margin: "0 0 0.35rem" }}>
                  Date naming (per series, under the series&apos; Plex options)
                </p>
                <p className="mono" style={{ margin: "0 0 0.75rem", wordBreak: "break-all" }}>
                  {naming.date_example}
                </p>
                <p className="muted" style={{ margin: "0 0 0.35rem" }}>Music</p>
                <p className="mono" style={{ margin: 0, wordBreak: "break-all" }}>
                  {naming.music_example}
                </p>
              </div>
            ) : null}

            <h3>Files next to each episode</h3>
            {toggle(
              "write_episode_thumbnails",
              "Episode thumbnails",
              "Saves the YouTube thumbnail as <episode>.jpg — Plex uses it as the episode image.",
            )}
            {toggle(
              "write_subtitles",
              "Subtitles",
              "Saves <episode>.en.srt beside the video. Series can override on/off.",
            )}
            {form.write_subtitles && (
              <>
                <div className="field">
                  <label htmlFor="subtitle_langs">Subtitle languages</label>
                  <input
                    id="subtitle_langs"
                    className="mono"
                    value={form.subtitle_langs || "en.*"}
                    onChange={set("subtitle_langs")}
                  />
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                    yt-dlp language list, e.g. <span className="mono">en.*</span> or{" "}
                    <span className="mono">en,es</span>.
                  </p>
                </div>
                {toggle(
                  "auto_subtitles",
                  "Include auto-generated captions",
                  "Used when the uploader didn't provide subtitles. Quality varies.",
                )}
              </>
            )}
            {toggle(
              "embed_metadata",
              "Embed title, date and description",
              "Written into the video file so the info travels with it.",
            )}
            {toggle("embed_chapters", "Embed chapters", "YouTube chapters become file chapters.")}
            {toggle(
              "set_file_mtime",
              "Set file date to upload date",
              "The file's modified time matches when the video was published.",
            )}
            {toggle(
              "hardlink_twins",
              "Hardlink videos that appear in two seasons",
              "Same video in Uploads and a playlist shares disk space (same drive only; otherwise copied).",
            )}
            {toggle(
              "write_nfo",
              "Write NFO files (Jellyfin / Kodi)",
              "Episode + tvshow.nfo for Jellyfin, Kodi or Emby. Plex ignores NFO files — leave off for Plex only.",
            )}
            {toggle(
              "music_album_folders",
              "Music album folders",
              "Artist/Album/Track.m4a (playlist name, or Singles) instead of Artist/Track.m4a.",
            )}

            <h3>Temporary download names</h3>
            <p className="muted" style={{ marginTop: 0 }}>
              yt-dlp downloads under these names first; ytarr then moves each file to the final name
              above. Only change them if you know yt-dlp templates.
            </p>
            <div className="field">
              <label htmlFor="output_template">Video download template</label>
              <textarea
                id="output_template"
                rows={3}
                value={form.output_template}
                onChange={set("output_template")}
              />
            </div>
            <div className="field">
              <label htmlFor="music_output_template">Music download template</label>
              <textarea
                id="music_output_template"
                rows={2}
                value={form.music_output_template}
                onChange={set("music_output_template")}
              />
            </div>
            <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
              <h3 style={{ marginTop: 0 }}>Plex tip</h3>
              <p className="muted" style={{ marginBottom: "0.5rem" }}>
                Use a Plex <strong>TV Shows</strong> library pointed at the video library root, with
                the <strong>Personal Media Shows</strong> agent and <strong>Local Media Assets</strong>{" "}
                enabled. Sort episodes <strong>Oldest first</strong> and turn on{" "}
                <strong>Use season titles</strong>.
              </p>
              <p className="muted" style={{ marginBottom: 0 }}>
                Each channel is a show (Uploads = Season 1, nested playlists = Season 2+), with{" "}
                <span className="mono">poster.jpg</span> and{" "}
                <span className="mono">seasonNN-poster.jpg</span> in the show folder. With Plex
                Connect on, ytarr pushes episode titles, descriptions, air dates and season names
                into Plex. Music uses <span className="mono">Artist/Title.m4a</span> with MusicBrainz
                tags and cover art embedded. Change the disk under{" "}
                <strong>System → Root Folders</strong> if the library lives on another drive.
              </p>
            </div>
          </>
        )}

        {section === "quality" && (
          <>
            <h3 style={{ marginTop: 0 }}>Video</h3>
            <div className="field">
              <label htmlFor="default_quality">Default video quality</label>
              <select
                id="default_quality"
                value={form.default_quality || "1080p"}
                onChange={set("default_quality")}
              >
                {DEFAULT_QUALITY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </div>
            {(form.default_quality || "1080p") === "custom" && (
              <div className="field">
                <label htmlFor="format">Custom video format selector</label>
                <input id="format" value={form.format} onChange={set("format")} />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  yt-dlp <span className="mono">-f</span> string when Default video quality is Custom.
                </p>
              </div>
            )}
            <div className="field">
              <label htmlFor="video_codec">Preferred video codec</label>
              <select id="video_codec" value={form.video_codec || "av1"} onChange={set("video_codec")}>
                <option value="av1">AV1 → VP9 / H.265 → H.264 (smallest files, recommended)</option>
                <option value="h264">H.264 (plays everywhere, larger files, max 1080p)</option>
                <option value="any">yt-dlp default</option>
              </select>
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                Resolution always wins — ytarr never drops to a lower resolution to get a codec. Some
                Plex clients (Apple TV, older Rokus / smart TVs) can&apos;t decode AV1 and will
                transcode; pick H.264 per series for those. Series can override.
              </p>
            </div>
            <div className="field">
              <label htmlFor="video_container">Container</label>
              <select
                id="video_container"
                value={form.video_container || ""}
                onChange={set("video_container")}
              >
                <option value="">Auto (MP4 for H.264, otherwise MKV)</option>
                <option value="mkv">MKV</option>
                <option value="mp4">MP4 (prefers AAC audio)</option>
              </select>
            </div>

            <h3>Short videos</h3>
            <label className="mode-option" style={{ marginBottom: "0.75rem" }}>
              <input
                type="checkbox"
                checked={form.skip_short_videos !== false}
                onChange={(e) => setForm((prev) => ({ ...prev, skip_short_videos: e.target.checked }))}
              />
              <span>
                <strong>Skip videos shorter than the minimum length</strong>
                <small>
                  On by default. Clips and Shorts are marked Ignored and the skip is logged. Music
                  sources are not affected.
                </small>
              </span>
            </label>
            {form.skip_short_videos !== false && (
              <div className="field">
                <label htmlFor="min_video_duration_seconds">Minimum video length (seconds)</label>
                <input
                  id="min_video_duration_seconds"
                  type="number"
                  min={1}
                  max={3600}
                  value={form.min_video_duration_seconds ?? 120}
                  onChange={set("min_video_duration_seconds")}
                />
              </div>
            )}

            <h3>Title rules</h3>
            <div className="field">
              <label htmlFor="skip_title_keywords">Skip titles containing</label>
              <input
                id="skip_title_keywords"
                value={form.skip_title_keywords ?? ""}
                onChange={set("skip_title_keywords")}
                placeholder="trailer, teaser, #shorts"
              />
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                Comma-separated words or phrases, matched as whole words. Matching new uploads are
                marked Ignored with the reason. Episodes you pick or retry yourself are still
                downloaded. Music sources are not affected. Each series can add its own rules under
                Edit.
              </p>
            </div>

            <h3>Music</h3>
            <div className="field">
              <label htmlFor="default_music_quality">Default music quality</label>
              <select
                id="default_music_quality"
                value={coerceQualityForMedia(form.default_music_quality || "best", "audio") || "best"}
                onChange={set("default_music_quality")}
              >
                {DEFAULT_MUSIC_QUALITY_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                Applied when Media type is Music and the source uses Default quality. YouTube has no
                true lossless audio (its best stream is ~130–160 kbps Opus). Lossless FLAC saves that
                stream exactly as delivered with no second lossy encode (~5× the size of AAC). AAC
                copies YouTube&apos;s ~128 kbps stream into .m4a untouched. Both embed cover art.
              </p>
            </div>
            {(form.default_music_quality || "best") === "custom" && (
              <div className="field">
                <label htmlFor="music_format">Custom music format selector</label>
                <input
                  id="music_format"
                  value={form.music_format || "ba/b"}
                  onChange={set("music_format")}
                />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  yt-dlp <span className="mono">-f</span> string for music (e.g.{" "}
                  <span className="mono">ba/b</span>).
                </p>
              </div>
            )}
          </>
        )}

        {section === "downloadclients" && (
          <>
            <div className="field">
              <label htmlFor="ytdlp_path">yt-dlp path</label>
              <input
                id="ytdlp_path"
                value={form.ytdlp_path}
                onChange={set("ytdlp_path")}
                placeholder="yt-dlp"
              />
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                Leave as <span className="mono">yt-dlp</span> to use the bundled Python module.
              </p>
            </div>
            <div className="field">
              <label htmlFor="ffmpeg_path">ffmpeg path</label>
              <input
                id="ffmpeg_path"
                value={form.ffmpeg_path || ""}
                onChange={set("ffmpeg_path")}
                placeholder="tools/ffmpeg/ffmpeg.exe (bundled)"
              />
            </div>
            <h3 style={{ marginTop: "0.5rem" }}>YouTube cookies</h3>
            <p className="muted" style={{ marginTop: 0 }}>
              ytarr cannot sign into Google by itself (YouTube blocks that for downloaders).
              When age-gated or members videos fail, export a Netscape cookies.txt from a
              browser already signed into YouTube, then upload it here. ytarr stores the file
              in its data folder — nothing opens a browser on this PC.
            </p>
            <div
              className="field"
              style={{
                padding: "0.85rem 1rem",
                border: "1px solid var(--border, #333)",
                borderRadius: 8,
                marginBottom: "1rem",
              }}
            >
              <p style={{ margin: "0 0 0.5rem" }}>
                Status:{" "}
                {ytCookies?.signed_in ? (
                  <span style={{ color: "var(--ok, #3d9a5f)" }}>Cookies on file</span>
                ) : (
                  <span className="muted">No cookies file</span>
                )}
                {ytCookies?.signed_in && ytCookies.mtime ? (
                  <span className="muted" style={{ marginLeft: "0.5rem", fontSize: "0.82rem" }}>
                    ({Math.round(ytCookies.bytes / 1024)} KB ·{" "}
                    {new Date(ytCookies.mtime).toLocaleString()})
                  </span>
                ) : null}
              </p>
              <ol
                className="muted"
                style={{ margin: "0 0 0.75rem", paddingLeft: "1.2rem", fontSize: "0.85rem" }}
              >
                <li>In your own browser (already signed into YouTube), install a cookies export extension such as &quot;Get cookies.txt LOCALLY&quot;.</li>
                <li>
                  Export cookies for <span className="mono">youtube.com</span>.
                </li>
                <li>Upload or paste that file below. Leave Off for normal public channels.</li>
              </ol>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", marginBottom: "0.75rem" }}>
                <label className="btn" style={{ cursor: busy ? "default" : "pointer" }}>
                  Upload cookies.txt
                  <input
                    type="file"
                    accept=".txt,text/plain"
                    style={{ display: "none" }}
                    disabled={busy}
                    onChange={(e: ChangeEvent<HTMLInputElement>) => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (!file) return;
                      runBusy(async () => {
                        const text = await file.text();
                        const st = await api.saveYoutubeCookies(text);
                        setYtCookies(st);
                        setForm((prev) => ({
                          ...prev,
                          ytdlp_cookies_path: st.path,
                          ytdlp_cookies_from_browser: "",
                        }));
                        setYtPaste("");
                        setMessage("YouTube cookies saved.");
                      });
                    }}
                  />
                </label>
                {ytCookies?.signed_in ? (
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm("Clear YouTube cookies from ytarr?")) return;
                      runBusy(async () => {
                        const st = await api.clearYoutubeCookies();
                        setYtCookies(st);
                        setForm((prev) => ({
                          ...prev,
                          ytdlp_cookies_path: "",
                        }));
                        setMessage("YouTube cookies cleared.");
                      });
                    }}
                  >
                    Clear cookies
                  </button>
                ) : null}
              </div>
              <label htmlFor="yt_cookies_paste" className="muted" style={{ fontSize: "0.82rem" }}>
                Or paste cookies.txt contents
              </label>
              <textarea
                id="yt_cookies_paste"
                value={ytPaste}
                onChange={(e) => setYtPaste(e.target.value)}
                rows={4}
                placeholder="# Netscape HTTP Cookie File…"
                style={{ width: "100%", marginTop: "0.35rem", fontFamily: "ui-monospace, monospace", fontSize: "0.78rem" }}
              />
              <button
                type="button"
                className="btn"
                style={{ marginTop: "0.5rem" }}
                disabled={busy || !ytPaste.trim()}
                onClick={() =>
                  runBusy(async () => {
                    const st = await api.saveYoutubeCookies(ytPaste);
                    setYtCookies(st);
                    setForm((prev) => ({
                      ...prev,
                      ytdlp_cookies_path: st.path,
                      ytdlp_cookies_from_browser: "",
                    }));
                    setYtPaste("");
                    setMessage("YouTube cookies saved.");
                  })
                }
              >
                Save pasted cookies
              </button>
              {ytCookies?.path ? (
                <p className="muted mono" style={{ margin: "0.65rem 0 0", fontSize: "0.75rem" }}>
                  {ytCookies.path}
                </p>
              ) : null}
            </div>

            <button
              type="button"
              className="btn"
              style={{ marginBottom: "0.75rem" }}
              onClick={() => setShowAdvancedCookies((v) => !v)}
            >
              {showAdvancedCookies ? "Hide" : "Show"} advanced cookie paths
            </button>
            {showAdvancedCookies ? (
              <>
                <div className="field">
                  <label htmlFor="ytdlp_cookies_path">Cookies file path (optional)</label>
                  <input
                    id="ytdlp_cookies_path"
                    value={form.ytdlp_cookies_path || ""}
                    onChange={set("ytdlp_cookies_path")}
                    placeholder="C:\path\to\cookies.txt"
                  />
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                    Leave blank after using Upload above — ytarr manages{" "}
                    <span className="mono">youtube-cookies.txt</span> in the data folder.
                  </p>
                </div>
                <div className="field">
                  <label htmlFor="ytdlp_cookies_from_browser">Cookies from browser (optional)</label>
                  <select
                    id="ytdlp_cookies_from_browser"
                    value={form.ytdlp_cookies_from_browser || ""}
                    onChange={set("ytdlp_cookies_from_browser")}
                  >
                    <option value="">Off</option>
                    <option value="firefox">Firefox</option>
                    <option value="chrome">Chrome</option>
                    <option value="edge">Edge</option>
                    <option value="brave">Brave</option>
                  </select>
                  {["chrome", "edge", "brave", "chromium"].includes(
                    (form.ytdlp_cookies_from_browser || "").toLowerCase(),
                  ) && !(form.ytdlp_cookies_path || "").trim() ? (
                    <div className="error" style={{ marginTop: "0.5rem" }}>
                      <strong>{(form.ytdlp_cookies_from_browser || "").toUpperCase()}</strong> while
                      open often blocks yt-dlp. Prefer YouTube sign-in upload above, or Firefox.
                    </div>
                  ) : (
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                      Prefer the upload above. Firefox is the only browser option that usually
                      works on Windows if you skip the cookies file.
                    </p>
                  )}
                </div>
              </>
            ) : null}
            <div className="field grow">
              <label htmlFor="concurrent">Concurrent downloads</label>
              <input
                id="concurrent"
                type="number"
                min={1}
                max={4}
                value={form.concurrent_downloads}
                onChange={set("concurrent_downloads")}
              />
            </div>

            <h3 style={{ marginTop: "1.25rem" }}>SponsorBlock</h3>
            <p className="muted" style={{ marginTop: 0 }}>
              Cuts community-marked ads, intros, and non-music talk from the file (needs ffmpeg).
              Unmarked videos download unchanged.
            </p>
            <label className="mode-option" style={{ marginBottom: "1rem" }}>
              <input
                type="checkbox"
                checked={form.sponsorblock_remove}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, sponsorblock_remove: e.target.checked }))
                }
              />
              <span>
                <strong>Remove SponsorBlock segments</strong>
                <small>Applies to both Video and Music downloads.</small>
              </span>
            </label>
            {!form.sponsorblock_remove &&
              toggle(
                "sponsorblock_mark",
                "Mark segments as chapters instead",
                "Keeps the full video and adds chapters for sponsor/intro/outro so you can skip them.",
              )}
            {(form.sponsorblock_remove || form.sponsorblock_mark) && (
              <>
                <div className="field">
                  <label htmlFor="sb_video">Video categories</label>
                  <input
                    id="sb_video"
                    className="mono"
                    value={form.sponsorblock_categories_video}
                    onChange={set("sponsorblock_categories_video")}
                  />
                </div>
                <div className="field">
                  <label htmlFor="sb_music">Music categories</label>
                  <input
                    id="sb_music"
                    className="mono"
                    value={form.sponsorblock_categories_music}
                    onChange={set("sponsorblock_categories_music")}
                  />
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                    <span className="mono">music_offtopic</span> targets talking / theme around the
                    track. Others: sponsor, intro, outro, selfpromo, interaction, preview, filler.
                  </p>
                </div>
              </>
            )}
          </>
        )}

        {section === "connect" && (
          <>
            <h3 style={{ marginTop: 0 }}>Plex Media Server</h3>
            <p className="muted" style={{ marginTop: 0 }}>
              After a download, rename, or delete-with-files, ytarr asks Plex to refresh the matching
              library (same idea as Sonarr → Connect → Plex).
            </p>
            <label className="mode-option" style={{ marginBottom: "1rem" }}>
              <input
                type="checkbox"
                checked={Boolean(form.plex_enabled)}
                onChange={(e) => setForm((prev) => ({ ...prev, plex_enabled: e.target.checked }))}
              />
              <span>
                <strong>Enable Plex Connect</strong>
                <small>Debounced refresh so burst downloads do not spam Plex.</small>
              </span>
            </label>
            <div className="field">
              <label htmlFor="plex_url">Plex URL</label>
              <input
                id="plex_url"
                value={form.plex_url || ""}
                onChange={set("plex_url")}
                placeholder="http://127.0.0.1:32400"
              />
            </div>
            <div className="field">
              <label htmlFor="plex_token">Plex token</label>
              <input
                id="plex_token"
                type="password"
                autoComplete="off"
                value={form.plex_token || ""}
                onChange={set("plex_token")}
                placeholder="X-Plex-Token"
              />
              <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                From plex.tv/claim or your Plex account XML (support article: finding an
                authentication token).
              </p>
            </div>
            <div className="field">
              <label htmlFor="plex_video_section">Video library section</label>
              <select
                id="plex_video_section"
                value={form.plex_video_section_id || ""}
                onChange={set("plex_video_section_id")}
              >
                <option value="">— select —</option>
                {plexSections.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} ({s.type}) #{s.id}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="plex_music_section">Music library section</label>
              <select
                id="plex_music_section"
                value={form.plex_music_section_id || ""}
                onChange={set("plex_music_section_id")}
              >
                <option value="">— select —</option>
                {plexSections.map((s) => (
                  <option key={`m-${s.id}`} value={s.id}>
                    {s.title} ({s.type}) #{s.id}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="plex_debounce">Refresh debounce (seconds)</label>
              <input
                id="plex_debounce"
                type="number"
                min={5}
                max={300}
                value={form.plex_refresh_debounce_seconds ?? 45}
                onChange={set("plex_refresh_debounce_seconds")}
              />
            </div>
            <div className="toolbar" style={{ marginBottom: "1.25rem" }}>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => {
                  void (async () => {
                    setBusy(true);
                    setError(null);
                    setMessage(null);
                    try {
                      const res = await api.plexTest({
                        plex_url: form.plex_url || undefined,
                        plex_token: form.plex_token || undefined,
                      });
                      if (!res.ok) {
                        setError(res.error || "Plex test failed");
                        return;
                      }
                      setPlexSections(res.sections || []);
                      setMessage(
                        `Plex OK — ${res.section_count ?? (res.sections || []).length} library section(s). Save to persist.`,
                      );
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    } finally {
                      setBusy(false);
                    }
                  })();
                }}
              >
                Test Plex
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => {
                  void (async () => {
                    setBusy(true);
                    setError(null);
                    try {
                      const res = await api.plexSections({
                        plex_url: form.plex_url || undefined,
                        plex_token: form.plex_token || undefined,
                      });
                      setPlexSections(res.sections || []);
                      setMessage(`Loaded ${res.sections.length} section(s). Save to persist URL/token.`);
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    } finally {
                      setBusy(false);
                    }
                  })();
                }}
              >
                Load sections
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || !form.plex_enabled}
                onClick={() => {
                  void (async () => {
                    setBusy(true);
                    setError(null);
                    setMessage(null);
                    try {
                      await api.updateSettings({
                        plex_enabled: form.plex_enabled,
                        plex_url: form.plex_url,
                        plex_token: form.plex_token,
                        plex_video_section_id: form.plex_video_section_id,
                        plex_music_section_id: form.plex_music_section_id,
                      });
                      const [v, a] = await Promise.all([
                        api.plexRefresh("video"),
                        api.plexRefresh("audio"),
                      ]);
                      setMessage(
                        `Plex refresh requested — video ok=${String(Boolean(v.ok))}, music ok=${String(Boolean(a.ok))}.`,
                      );
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    } finally {
                      setBusy(false);
                    }
                  })();
                }}
              >
                Refresh Plex now
              </button>
            </div>

            {plexWarnings && plexWarnings.length > 0 && (
              <div className="error" style={{ marginBottom: "1rem" }}>
                <strong>Plex setup checks</strong>
                <ul style={{ margin: "0.35rem 0 0", paddingLeft: "1.2rem" }}>
                  {plexWarnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </div>
            )}
            {plexWarnings && plexWarnings.length === 0 && form.plex_enabled && (
              <p className="muted" style={{ marginTop: 0 }}>
                Plex setup checks passed (library type, agent, and folder).
              </p>
            )}

            <h3>Plex metadata</h3>
            {toggle(
              "plex_push_metadata",
              "Push metadata to Plex",
              "After scans, sets episode titles, descriptions and air dates, season names (playlist names; Uploads for the channel) and show summaries.",
            )}
            {toggle(
              "plex_watch_sync",
              "Read watched state from Plex",
              "Shows watched badges and powers per-series delete-after-watched rules. Checked hourly.",
            )}
            {toggle(
              "plex_empty_trash",
              "Empty Plex trash after ytarr removes files",
              "Only after ytarr's own renames, upgrades and deletes. Off keeps Plex's default behaviour.",
            )}
            <div className="toolbar" style={{ marginBottom: "1.25rem" }}>
              <button
                type="button"
                className="btn"
                disabled={busy || !form.plex_enabled}
                onClick={() =>
                  runBusy(async () => {
                    await api.plexSync();
                    setMessage("Plex metadata + watch sync started in the background.");
                  })
                }
              >
                Sync with Plex now
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  runBusy(async () => {
                    setPlexWarnings((await api.plexHealth()).warnings);
                  })
                }
              >
                Re-check Plex setup
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  runBusy(async () => {
                    setWatchPreview(await api.watchRulesPreview());
                  })
                }
              >
                Preview watch rules
              </button>
            </div>
            {watchPreview && (
              <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
                <p style={{ marginTop: 0 }}>
                  {watchPreview.dry_run
                    ? `${watchPreview.items.length} episode(s) would be deleted by series watch rules.`
                    : `Deleted ${watchPreview.deleted} episode(s).`}
                </p>
                {watchPreview.items.length > 0 && (
                  <ul style={{ maxHeight: 220, overflow: "auto", paddingLeft: "1.2rem" }}>
                    {watchPreview.items.map((i) => (
                      <li key={i.video_db_id}>
                        <strong>{i.source_title}</strong> — {i.title}{" "}
                        <span className="muted">({i.reason})</span>
                      </li>
                    ))}
                  </ul>
                )}
                {watchPreview.dry_run && watchPreview.items.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm(`Delete ${watchPreview.items.length} file(s) now?`)) return;
                      runBusy(async () => {
                        setWatchPreview(await api.watchRulesApply());
                      });
                    }}
                  >
                    Delete these now
                  </button>
                )}
              </div>
            )}

            <h3>Webhook / Discord</h3>
            <p className="muted" style={{ marginTop: 0 }}>
              Optional Discord-compatible webhook on grab, import, and download failure.
            </p>
            <div className="field">
              <label htmlFor="webhook">Webhook URL</label>
              <input
                id="webhook"
                value={form.connect_webhook_url || ""}
                onChange={set("connect_webhook_url")}
                placeholder="https://discord.com/api/webhooks/…"
              />
            </div>
            <label className="check-row">
              <input
                type="checkbox"
                checked={form.connect_on_grab === true}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, connect_on_grab: e.target.checked }))
                }
              />
              <span>Notify on grab (Interactive Search)</span>
            </label>
            <label className="mode-option">
              <input
                type="checkbox"
                checked={form.connect_on_download !== false}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, connect_on_download: e.target.checked }))
                }
              />
              <span>Notify on import</span>
            </label>
            <label className="mode-option" style={{ marginBottom: "1rem" }}>
              <input
                type="checkbox"
                checked={form.connect_on_failure !== false}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, connect_on_failure: e.target.checked }))
                }
              />
              <span>Notify on download failure</span>
            </label>
          </>
        )}

        {section === "general" && (
          <>
            <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
              <h3 style={{ marginTop: 0 }}>Appearance</h3>
              <p className="muted" style={{ marginTop: 0 }}>
                Forest is the green accent. YouTube uses scarlet. Teal is the light Sonarr header.
              </p>
              <div className="theme-option-grid">
                {THEME_OPTIONS.map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    className={`theme-option ${theme === opt.id ? "active" : ""}`}
                    onClick={() => {
                      setTheme(opt.id);
                      applyTheme(opt.id);
                    }}
                  >
                    <span className={`theme-swatch ${opt.id}`} aria-hidden />
                    <span>
                      <strong>{opt.label}</strong>
                      <small>{opt.blurb}</small>
                    </span>
                  </button>
                ))}
              </div>
            </div>

            <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
              <h3 style={{ marginTop: 0 }}>Security — Authentication</h3>
              <p className="muted" style={{ marginTop: 0 }}>
                Forms login for the web UI (like Sonarr). Mobile hubs still use the API key below.
              </p>
              <div className="field">
                <label htmlFor="auth_method">Authentication</label>
                <select
                  id="auth_method"
                  value={form.authentication_method}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      authentication_method: e.target.value as "none" | "forms",
                    }))
                  }
                >
                  <option value="forms">Forms (username / password)</option>
                  <option value="none">None (API key only)</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="auth_user">Username</label>
                <input
                  id="auth_user"
                  value={form.username}
                  onChange={(e) => setForm((prev) => ({ ...prev, username: e.target.value }))}
                  autoComplete="username"
                />
              </div>
              <div className="field">
                <label htmlFor="auth_pass">
                  Password {form.has_password ? "(leave blank to keep current)" : ""}
                </label>
                <input
                  id="auth_pass"
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  autoComplete="new-password"
                  placeholder={form.has_password ? "••••••••" : "Set a password"}
                />
              </div>
            </div>

            <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
              <h3 style={{ marginTop: 0 }}>Security — API Key</h3>
              <p className="muted" style={{ marginTop: 0 }}>
                Same idea as Sonarr/Radarr. Paste this key and one of the addresses below into Arrs
                Hub. Requests use the <span className="mono">X-Api-Key</span> header.
              </p>
              {hub && (
                <div className="hub-addresses">
                  {[{ url: hub.local, hint: "Arrs Hub on this PC" }, ...hub.network.filter((u) => u !== hub.local).map((url) => ({ url, hint: "Arrs Hub on another device" }))].map(
                    (a) => (
                      <div className="hub-address" key={a.url}>
                        <div>
                          <div className="muted" style={{ fontSize: "0.8rem" }}>{a.hint}</div>
                          <span className="mono">{a.url}</span>
                        </div>
                        <button
                          className="btn"
                          type="button"
                          aria-label={`Copy ${a.url}`}
                          onClick={() => void copyText(a.url, "Address")}
                        >
                          Copy
                        </button>
                      </div>
                    ),
                  )}
                  {hub.network.length === 0 && (
                    <p className="muted" style={{ margin: 0, fontSize: "0.82rem" }}>
                      ytarr only listens on this PC. To reach it from another device, set the bind
                      address to <span className="mono">0.0.0.0</span> and restart ytarr.
                    </p>
                  )}
                </div>
              )}
              <div className="field">
                <label htmlFor="api_key">API key</label>
                <input
                  id="api_key"
                  className="mono"
                  value={form.api_key}
                  readOnly
                  onFocus={(e) => e.target.select()}
                />
              </div>
              <div className="row" style={{ gap: "0.5rem", marginBottom: "0.75rem" }}>
                <button className="btn" type="button" disabled={busy || !form.api_key} onClick={() => void onCopyKey()}>
                  Copy
                </button>
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  onClick={() => void onRegenerateKey()}
                >
                  Regenerate
                </button>
              </div>
              <label className="mode-option" style={{ marginBottom: 0 }}>
                <input
                  type="checkbox"
                  checked={form.api_auth_required}
                  onChange={(e) =>
                    setForm((prev) => ({ ...prev, api_auth_required: e.target.checked }))
                  }
                />
                <span>
                  <strong>Require API key for /api</strong>
                  <small>
                    Keep on when exposing ytarr on your LAN. Logged-in browsers use a session
                    cookie; hubs use the API key.
                  </small>
                </span>
              </label>
              <div className="field" style={{ marginTop: "0.75rem" }}>
                <label htmlFor="trusted_proxies">Trusted reverse proxies</label>
                <input
                  id="trusted_proxies"
                  className="mono"
                  value={(form.trusted_proxies || []).join(",")}
                  onChange={(e) =>
                    setForm((prev) => ({ ...prev, trusted_proxies: e.target.value.split(",").map((s) => s.trim()) }))
                  }
                  placeholder="127.0.0.1,::1"
                />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  Only these addresses may set <span className="mono">X-Forwarded-For</span> (used for
                  login lockout). Leave the default unless a proxy on another machine fronts ytarr.
                </p>
              </div>
              <div className="field">
                <label htmlFor="cors_allowed_origins">Extra allowed web origins (CORS)</label>
                <input
                  id="cors_allowed_origins"
                  className="mono"
                  value={(form.cors_allowed_origins || []).join(",")}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      cors_allowed_origins: e.target.value.split(",").map((s) => s.trim()),
                    }))
                  }
                  placeholder="https://hub.example.com"
                />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  localhost, your LAN and the Arrs Hub mobile app are always allowed. Add other browser
                  origins here (restart ytarr to apply).
                </p>
              </div>
            </div>

            <div className="row">
              <div className="field grow">
                <label htmlFor="host">Bind address</label>
                <input
                  id="host"
                  value={form.host}
                  onChange={set("host")}
                  onBlur={() => {
                    let h = form.host.trim();
                    while (h.endsWith(".")) h = h.slice(0, -1).trimEnd();
                    const cleaned = h || "127.0.0.1";
                    if (cleaned !== form.host) setForm((prev) => ({ ...prev, host: cleaned }));
                  }}
                />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  Use <span className="mono">0.0.0.0</span> so phones / port-forward can reach ytarr.
                  Changing bind does <strong>not</strong> hot-reload — tray → <strong>Quit</strong>, then
                  start again. <span className="mono">127.0.0.1</span> is this-PC-only.
                </p>
                {form.config_path && (
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.78rem" }}>
                    Config file: <span className="mono">{form.config_path}</span>
                  </p>
                )}
                {form.listen_host != null && (
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.78rem" }}>
                    Process listening now:{" "}
                    <span className="mono">
                      {form.listen_host}:{form.listen_port}
                    </span>
                    {form.restart_required ? " — RESTART REQUIRED for saved bind" : ""}
                  </p>
                )}
              </div>
              <div className="field grow">
                <label htmlFor="port">Port</label>
                <input id="port" type="number" value={form.port} onChange={set("port")} />
              </div>
            </div>
            <div className="field">
              <label htmlFor="poll">Poll interval (minutes)</label>
              <input
                id="poll"
                type="number"
                min={1}
                value={form.poll_interval_minutes}
                onChange={set("poll_interval_minutes")}
              />
            </div>
            <label className="mode-option" style={{ marginBottom: "1rem" }}>
              <input
                type="checkbox"
                checked={form.nocheck_certificates}
                onChange={(e) =>
                  setForm((prev) => ({ ...prev, nocheck_certificates: e.target.checked }))
                }
              />
              <span>
                <strong>Skip HTTPS certificate checks</strong>
                <small>
                  Off by default. Prefer a VPN on broken guest Wi‑Fi instead of disabling certs.
                </small>
              </span>
            </label>
          </>
        )}

        <button className="btn btn-primary" type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save changes"}
        </button>
      </form>
    </>
  );
}
