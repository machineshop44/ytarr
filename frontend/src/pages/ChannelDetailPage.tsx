import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api,
  posterKey,
  type DownloadJob,
  type PlaylistEntryPreview,
  type RenameItem,
  type RenumberPreview,
  type SearchHit,
  type Source,
  type Video,
} from "../api";
import {
  AlbumMonitorRow,
  EpisodeTable,
  TrackMonitorRow,
  albumSubtitle,
  trackIsMonitored,
} from "../components/AlbumMonitor";
import { findExistingPlaylist } from "../components/playlistMatch";
import { PosterPicker } from "../components/PosterPicker";
import { refreshActivity } from "../components/ActivityIndicator";
import { MEDIA_TYPE_OPTIONS, coerceQualityForMedia, qualityLabel, qualityOptionsFor } from "../qualityOptions";

type SeriesTab = "episodes" | "history" | "rename";

async function kickQueue() {
  void api.processQueue().catch(() => undefined);
}

function formatCompact(n: number): string {
  return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(
    n,
  );
}

export function ChannelDetailPage() {
  const { sourceId } = useParams();
  const navigate = useNavigate();
  const id = Number(sourceId);

  const [source, setSource] = useState<Source | null>(null);
  const [allSources, setAllSources] = useState<Source[]>([]);
  const [playlists, setPlaylists] = useState<SearchHit[]>([]);
  const [uploadVideos, setUploadVideos] = useState<Video[]>([]);
  const [albumTracks, setAlbumTracks] = useState<Record<number, Video[]>>({});
  const [previewEntries, setPreviewEntries] = useState<Record<string, PlaylistEntryPreview[]>>(
    {},
  );
  const [previewLoading, setPreviewLoading] = useState<Record<string, boolean>>({});
  /** Optimistic picks while selective add/sync is still running. */
  const [previewPicked, setPreviewPicked] = useState<Record<string, Set<string>>>({});
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [loadingPlaylists, setLoadingPlaylists] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [tab, setTab] = useState<SeriesTab>("episodes");
  const [overviewOpen, setOverviewOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editFolder, setEditFolder] = useState("");
  const [editEnabled, setEditEnabled] = useState(true);
  const [editMode, setEditMode] = useState("all");
  const [editQuality, setEditQuality] = useState("");
  const [editMediaType, setEditMediaType] = useState("video");
  const [editTags, setEditTags] = useState("");
  const [editSkipWords, setEditSkipWords] = useState("");
  const [editRequireWords, setEditRequireWords] = useState("");
  const [posterOpen, setPosterOpen] = useState(false);
  const closePoster = useCallback(() => setPosterOpen(false), []);
  const [editPlex, setEditPlex] = useState({
    naming_mode: "episode" as "episode" | "date",
    video_codec: "",
    container: "",
    subtitles: "",
    delete_watched_days: 0,
    keep_last: 0,
  });
  const [renumber, setRenumber] = useState<RenumberPreview | null>(null);
  const [ixOpen, setIxOpen] = useState(false);
  const [ixQuery, setIxQuery] = useState("");
  const [ixResults, setIxResults] = useState<
    { title: string; id: string | null; url: string; in_library?: boolean; library_status?: string }[]
  >([]);
  const [ixBusy, setIxBusy] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteFiles, setDeleteFiles] = useState(false);
  const previewPollGen = useRef(0);

  // History
  const [historyJobs, setHistoryJobs] = useState<DownloadJob[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  // Rename
  const [renameItems, setRenameItems] = useState<RenameItem[]>([]);
  const [renameSelected, setRenameSelected] = useState<Set<number>>(new Set());
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameNeeds, setRenameNeeds] = useState(0);

  const relatedSourceIds = useMemo(() => {
    if (!source) return [] as number[];
    const ids = new Set<number>([source.id]);
    for (const hit of playlists) {
      const existing = findExistingPlaylist(allSources, hit);
      if (existing) ids.add(existing.id);
    }
    return [...ids].sort((a, b) => a - b);
  }, [source, playlists, allSources]);

  /** YouTube ids already covered by a monitored playlist — omit these from Uploads UI. */
  const playlistOwnedIds = useMemo(() => {
    const ids = new Set<string>();
    for (const hit of playlists) {
      const existing = findExistingPlaylist(allSources, hit);
      if (!existing?.enabled) continue;
      for (const v of albumTracks[existing.id] || []) {
        ids.add(v.video_id);
      }
    }
    return ids;
  }, [playlists, allSources, albumTracks]);

  const uploadVideosVisible = useMemo(() => {
    if (!playlistOwnedIds.size) return uploadVideos;
    return uploadVideos.filter((v) => !playlistOwnedIds.has(v.video_id));
  }, [uploadVideos, playlistOwnedIds]);

  const loadCore = useCallback(async (opts?: { catalog?: boolean }) => {
    if (!Number.isFinite(id)) throw new Error("Invalid source");
    const [found, vids] = await Promise.all([
      api.source(id),
      api.videos({ source_id: id }),
    ]);
    setSource(found);
    setUploadVideos(vids);
    let sources: Source[] = [];
    if (opts?.catalog) {
      sources = await api.sources();
      setAllSources(sources);
    } else {
      setAllSources((prev) =>
        prev.map((s) => (s.id === found.id ? { ...s, ...found } : s)),
      );
    }
    return { source: found, sources };
  }, [id]);

  useEffect(() => {
    let alive = true;
    let playlistsLoaded = false;
    const run = async () => {
      setLoading(true);
      setError(null);
      try {
        const { source: found } = await loadCore({ catalog: true });
        if (!alive) return;
        if (found.source_type === "channel" && !playlistsLoaded) {
          playlistsLoaded = true;
          setLoadingPlaylists(true);
          try {
            const res = await api.channelPlaylists(found.url, 50);
            if (!alive) return;
            setPlaylists(res.results);
          } catch (err) {
            // Playlist tree is optional — don't block the series page (e.g. cookie DB errors)
            if (alive) {
              setError(
                `Playlists could not refresh: ${
                  err instanceof Error ? err.message : String(err)
                }`,
              );
            }
          } finally {
            if (alive) setLoadingPlaylists(false);
          }
        } else if (found.source_type !== "channel") {
          setPlaylists([]);
          setExpandedKeys(new Set(["self"]));
        }
      } catch (err) {
        if (alive) setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (alive) setLoading(false);
      }
    };
    void run();
    return () => {
      alive = false;
    };
  }, [loadCore]);

  // Cancel in-flight preview episode polls when leaving this series page
  useEffect(() => {
    return () => {
      previewPollGen.current += 1;
    };
  }, [id]);

  // Quiet core refresh — do not re-run playlist waterfall when initialized flips
  useEffect(() => {
    let inFlight = false;
    let alive = true;
    const sourceId = id;
    const ms = source && !source.initialized ? 2000 : 8000;
    const tick = () => {
      if (inFlight || document.hidden || !alive) return;
      inFlight = true;
      void loadCore()
        .catch(() => undefined)
        .finally(() => {
          inFlight = false;
        });
    };
    const timer = window.setInterval(tick, ms);
    const onVis = () => {
      if (!document.hidden && !inFlight && alive) void loadCore().catch(() => undefined);
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      alive = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
      void sourceId;
    };
  }, [loadCore, source?.initialized, id]);

  const loadHistory = useCallback(async (sourceIds: number[], opts?: { quiet?: boolean }) => {
    if (!opts?.quiet) setHistoryLoading(true);
    try {
      const batches = await Promise.all(
        sourceIds.map((sid) =>
          Promise.all([
            api.queue({ status: "active", source_id: sid, limit: 100 }),
            api.queue({ status: "history", source_id: sid, limit: 100 }),
          ]),
        ),
      );
      const merged = new Map<number, DownloadJob>();
      for (const [active, hist] of batches) {
        for (const j of [...active, ...hist]) merged.set(j.id, j);
      }
      const list = [...merged.values()].sort((a, b) => b.id - a.id);
      setHistoryJobs(list);
    } catch (err) {
      if (!opts?.quiet) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!opts?.quiet) setHistoryLoading(false);
    }
  }, []);

  const loadRename = useCallback(async (sourceIds: number[], opts?: { quiet?: boolean }) => {
    if (!opts?.quiet) setRenameBusy(true);
    try {
      const previews = await Promise.all(sourceIds.map((sid) => api.renamePreview(sid)));
      const items = previews.flatMap((p) => p.items);
      const needs = previews.reduce((n, p) => n + p.needs_rename_count, 0);
      setRenameItems(items);
      setRenameNeeds(needs);
      setRenameSelected(new Set(items.filter((i) => i.needs_rename).map((i) => i.video_db_id)));
    } catch (err) {
      if (!opts?.quiet) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!opts?.quiet) setRenameBusy(false);
    }
  }, []);

  // Sources added before we stored the About text have description null — backfill once.
  const needsMetadata = Boolean(source) && source?.description == null;
  useEffect(() => {
    if (!needsMetadata || !Number.isFinite(id)) return;
    let cancelled = false;
    void api
      .refreshSourceMetadata(id)
      .then((updated) => {
        if (!cancelled) setSource(updated);
      })
      .catch(() => {
        // Mark as looked-up-empty so we stop showing "Loading…" forever
        if (!cancelled) {
          setSource((prev) => (prev && prev.id === id ? { ...prev, description: "" } : prev));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [id, needsMetadata]);

  // Rename preview is expensive on large libraries — only when the Rename tab is open
  useEffect(() => {
    if (tab !== "rename" || !relatedSourceIds.length) return;
    void loadRename(relatedSourceIds, { quiet: true });
  }, [tab, relatedSourceIds, loadRename]);

  const relatedKey = relatedSourceIds.join(",");

  useEffect(() => {
    if (!relatedKey || tab !== "history") return;
    const ids = relatedKey.split(",").map(Number);
    void loadHistory(ids);
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void loadHistory(ids, { quiet: true });
    }, 4000);
    const onVis = () => {
      if (!document.hidden) void loadHistory(ids, { quiet: true });
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [tab, relatedKey, loadHistory]);

  const loadAlbumTracks = async (sourceId: number, opts?: { refresh?: boolean }) => {
    if (opts?.refresh) {
      try {
        await api.checkSource(sourceId);
      } catch {
        /* still try to list what we have */
      }
    }
    const vids = await api.videos({ source_id: sourceId });
    setAlbumTracks((prev) => ({ ...prev, [sourceId]: vids }));
    // Keep library counts fresh after catalog sync
    if (opts?.refresh) {
      try {
        const sources = await api.sources();
        setAllSources(sources);
        const found = sources.find((s) => s.id === id);
        if (found) setSource(found);
      } catch {
        /* ignore */
      }
    }
    return vids;
  };

  const refreshUploadsCatalog = async () => {
    if (!source) return;
    try {
      await api.checkSource(source.id);
      await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const loadPlaylistPreview = async (key: string, url: string) => {
    setPreviewLoading((prev) => ({ ...prev, [key]: true }));
    try {
      const res = await api.playlistEntries(url, 500);
      setPreviewEntries((prev) => ({ ...prev, [key]: res.entries }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setPreviewEntries((prev) => ({ ...prev, [key]: prev[key] || [] }));
    } finally {
      setPreviewLoading((prev) => ({ ...prev, [key]: false }));
    }
  };

  const toggleExpand = async (key: string, playlistSource?: Source, previewUrl?: string) => {
    const willExpand = !expandedKeys.has(key);
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
    if (playlistSource) {
      try {
        const cached = albumTracks[playlistSource.id];
        if (cached == null) {
          const vids = await loadAlbumTracks(playlistSource.id);
          if (!vids.length) {
            await loadAlbumTracks(playlistSource.id, { refresh: true });
          }
        } else if (!cached.length) {
          await loadAlbumTracks(playlistSource.id, { refresh: true });
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } else if (willExpand && previewUrl) {
      if (previewEntries[key] == null && !previewLoading[key]) {
        await loadPlaylistPreview(key, previewUrl);
      }
    } else if (willExpand && (key === "uploads" || key === "self") && !uploadVideos.length) {
      // Structure-only channels used to skip Uploads enumeration — pull catalog on expand
      await refreshUploadsCatalog();
    }
  };

  const expandAllSeasons = async () => {
    const keys = [...playlists.map((h) => h.id || h.url), "uploads"];
    setExpandedKeys(new Set(keys));
    for (const hit of playlists) {
      const existing = findExistingPlaylist(allSources, hit);
      const key = hit.id || hit.url;
      if (existing && albumTracks[existing.id] == null) {
        try {
          await loadAlbumTracks(existing.id);
        } catch {
          /* ignore */
        }
      } else if (!existing && previewEntries[key] == null) {
        try {
          await loadPlaylistPreview(key, hit.url);
        } catch {
          /* ignore */
        }
      }
    }
    if (source && !uploadVideos.length) {
      await refreshUploadsCatalog();
    }
  };

  const collapseAllSeasons = () => setExpandedKeys(new Set());

  const runToolbar = async (
    key: string,
    fn: () => Promise<void>,
    okMsg: string,
    opts?: { skipReload?: boolean },
  ) => {
    setBusyKey(key);
    setError(null);
    setMessage(null);
    try {
      await fn();
      setMessage(okMsg);
      if (!opts?.skipReload) await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const onRefresh = () =>
    void runToolbar(
      "refresh",
      async () => {
        if (!source) return;
        await api.checkSource(source.id);
        refreshActivity();
        await api.refreshArtwork(source.id);
        for (const hit of playlists) {
          const existing = findExistingPlaylist(allSources, hit);
          if (existing?.enabled) {
            await api.checkSource(existing.id);
            await loadAlbumTracks(existing.id);
          }
        }
        await kickQueue();
      },
      "Refreshed series metadata and checked for new videos.",
    );

  const onSearchAll = () => {
    if (!source) return;
    if (
      !window.confirm(
        `Search monitored episodes for ${source.title}?\n\n` +
          `Only episodes with the monitor bookmark checked (Wanted / Failed) are queued.\n` +
          `Unchecked Seen episodes stay off the queue — use Series list → Download all if you really want the entire catalog.`,
      )
    ) {
      return;
    }
    void runToolbar(
      "search",
      async () => {
        await api.searchMonitoredSource(source.id);
        for (const hit of playlists) {
          const existing = findExistingPlaylist(allSources, hit);
          if (existing?.enabled) await api.searchMonitoredSource(existing.id);
        }
        await kickQueue();
      },
      "Search monitored queued — check Activity for progress.",
    );
  };

  const openEdit = () => {
    if (!source) return;
    setEditTitle(source.title);
    setEditFolder(source.folder_name || "");
    setEditEnabled(source.enabled);
    setEditMode(source.monitor_mode || "all");
    setEditQuality(coerceQualityForMedia(source.quality || "", source.media_type || "video"));
    setEditMediaType(source.media_type || "video");
    setEditTags(source.tags || "");
    setEditSkipWords(source.skip_title_keywords || "");
    setEditRequireWords(source.require_title_keywords || "");
    setEditPlex({
      naming_mode: source.naming_mode || "episode",
      video_codec: source.video_codec || "",
      container: source.container || "",
      subtitles: source.subtitles || "",
      delete_watched_days: source.delete_watched_days || 0,
      keep_last: source.keep_last || 0,
    });
    setEditOpen(true);
  };

  const saveEdit = async () => {
    if (!source) return;
    const qualityChanged =
      (editQuality || "").trim().toLowerCase() !== (source.quality || "").trim().toLowerCase();
    if (qualityChanged && source.downloaded_count > 0) {
      if (
        !window.confirm(
          `Change quality and re-queue ${source.downloaded_count} downloaded episode(s) for upgrade?\n\n` +
            `Old files will be replaced when new downloads finish.`,
        )
      ) {
        return;
      }
    }
    setBusyKey("edit");
    setError(null);
    try {
      const folderEditable = !source.parent_source_id;
      const nextFolder = editFolder.trim();
      const folderChanged =
        folderEditable && nextFolder !== (source.folder_name || "").trim();
      if (
        folderChanged &&
        source.downloaded_count > 0 &&
        !window.confirm(
          `Move the series folder from "${source.folder_name}" to "${nextFolder}"?\n\n` +
            `Episode files are renamed to match, the same as Sonarr. Plex will rescan ` +
            `and watch state may reset for renamed episodes.`,
        )
      ) {
        setBusyKey(null);
        return;
      }
      const body: Parameters<typeof api.patchSource>[1] = {
        title: editTitle.trim() || source.title,
        enabled: editEnabled,
        quality: editQuality,
        media_type: editMediaType,
        tags: editTags,
        skip_title_keywords: editSkipWords,
        require_title_keywords: editRequireWords,
        ...(folderEditable ? { folder_name: nextFolder } : {}),
        ...editPlex,
      };
      const namingChanged = editPlex.naming_mode !== (source.naming_mode || "episode");
      if (
        namingChanged &&
        source.downloaded_count > 0 &&
        !window.confirm(
          `Switch to ${editPlex.naming_mode === "date" ? "date" : "episode"} naming and rename ` +
            `${source.downloaded_count} file(s) on disk? Plex watch state may reset for renamed episodes.`,
        )
      ) {
        setBusyKey(null);
        return;
      }
      // Never convert a one-shot video into full catalog monitoring via Edit
      if (source.monitor_mode !== "video") {
        body.monitor_mode = editMode;
      }
      const updated = await api.patchSource(source.id, body);
      setSource(updated);
      setEditOpen(false);
      setMessage(
        folderChanged
          ? "Series folder updated. Episode files are being renamed to match."
          : qualityChanged && source.downloaded_count > 0
            ? "Series settings saved — quality upgrades queued."
            : "Series settings saved.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const runInteractiveSearch = async () => {
    if (!source) return;
    setIxBusy(true);
    setError(null);
    try {
      const res = await api.interactiveSearch(source.id, ixQuery || source.title);
      setIxResults(res.results);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIxBusy(false);
    }
  };

  const grabInteractiveResult = async (r: {
    id?: string | null;
    title: string;
    url: string;
  }) => {
    if (!source || !r.id) return;
    setIxBusy(true);
    setError(null);
    try {
      const res = await api.interactiveGrab(source.id, {
        video_id: r.id,
        title: r.title,
        url: r.url,
      });
      setMessage(res.message || "Queued.");
      setIxResults((prev) =>
        prev.map((row) =>
          row.id === r.id
            ? { ...row, in_library: true, library_status: res.status || "wanted" }
            : row,
        ),
      );
      await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIxBusy(false);
    }
  };

  const onDelete = () => {
    if (!source) return;
    setDeleteFiles(false);
    setDeleteOpen(true);
  };

  const confirmDelete = async () => {
    if (!source) return;
    setDeleteOpen(false);
    void runToolbar(
      "delete",
      async () => {
        const result = await api.deleteSource(source.id, { deleteFiles });
        if (result.errors?.length) {
          throw new Error(result.errors.join("; "));
        }
        navigate("/");
      },
      deleteFiles ? "Removed series and deleted files." : "Removed from library (files kept).",
      { skipReload: true },
    );
  };

  const uploadsMonitored =
    Boolean(source?.enabled) && source?.monitor_mode !== "none" && source?.monitor_mode !== "video";

  const toggleUploadsMonitor = async () => {
    if (!source) return;
    setBusyKey("uploads-mon");
    setError(null);
    try {
      if (!uploadsMonitored) {
        if (
          !window.confirm(
            `Monitor Uploads for future videos only?\n\n` +
              `Previously ignored episodes stay ignored. Use Search to grab missing (seen) ones.`,
          )
        ) {
          return;
        }
        await api.patchSource(source.id, { enabled: true, monitor_mode: "new" });
        await api.checkSource(source.id);
        await kickQueue();
        setMessage("Uploads monitored — future uploads only.");
      } else {
        await api.patchSource(source.id, { enabled: false, monitor_mode: "none" });
        setMessage("Uploads unmonitored.");
      }
      await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const togglePlaylistMonitor = async (hit: SearchHit, existing?: Source) => {
    if (!source) return;
    const channelId = source.id;
    setBusyKey(hit.url);
    setError(null);
    setMessage(null);
    try {
      if (existing?.enabled) {
        await api.patchSource(existing.id, { enabled: false });
        setMessage(`Unmonitored ${existing.title}.`);
      } else if (existing) {
        if (
          !window.confirm(
            `Monitor “${existing.title}” for future uploads only?\n\n` +
              `This will NOT re-download previously ignored episodes. ` +
              `Use Search if you want missing (seen) episodes.`,
          )
        ) {
          return;
        }
        await api.patchSource(existing.id, {
          enabled: true,
          monitor_mode: "new",
          parent_source_id: channelId,
          title: hit.title || existing.title,
        });
        await api.checkSource(existing.id);
        await kickQueue();
        setMessage(`Monitoring ${existing.title} — future uploads only.`);
        await loadAlbumTracks(existing.id);
      } else {
        if (
          !window.confirm(
            `Add “${hit.title}” and download the FULL playlist now?\n\n` +
              `Cancel and expand the playlist to pick individual episodes instead.`,
          )
        ) {
          return;
        }
        const created = await api.addSource(hit.url, "all", {
          quality: source.quality || "",
          media_type: (source.media_type as "video" | "audio") || "video",
          title: hit.title,
          yt_id: hit.id,
          thumbnail_url: hit.thumbnail_url,
          parent_source_id: channelId,
        });
        await kickQueue();
        setMessage(`Monitoring ${created.title} — downloading.`);
        await loadCore();
        await loadAlbumTracks(created.id);
        setExpandedKeys((prev) => new Set(prev).add(hit.id || hit.url));
      }
      await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const toggleTrack = async (video: Video) => {
    setBusyKey(`v-${video.id}`);
    setError(null);
    try {
      if (trackIsMonitored(video.status)) {
        await api.ignoreVideo(video.id);
      } else {
        await api.retryVideo(video.id);
        await kickQueue();
      }
      await loadCore();
      if (video.source_id !== id) {
        await loadAlbumTracks(video.source_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const downloadPreviewEpisode = async (hit: SearchHit, entry: PlaylistEntryPreview) => {
    if (!source) return;
    const key = hit.id || hit.url;
    setBusyKey(`preview-${entry.video_id}`);
    setError(null);
    setMessage(null);
    try {
      const existing = findExistingPlaylist(allSources, hit);
      const wantedIds = new Set<string>([entry.video_id]);
      if (existing) {
        let tracks = albumTracks[existing.id];
        if (tracks == null) tracks = await loadAlbumTracks(existing.id);
        for (const v of tracks || []) {
          if (trackIsMonitored(v.status)) wantedIds.add(v.video_id);
        }
      }
      setPreviewPicked((prev) => {
        const next = { ...prev };
        const set = new Set(next[key] || []);
        set.add(entry.video_id);
        next[key] = set;
        return next;
      });
      const created = await api.addSource(hit.url, "all", {
        wanted_video_ids: [...wantedIds],
        quality: source.quality || "",
        media_type: (source.media_type as "video" | "audio") || "video",
        title: hit.title,
        yt_id: hit.id,
        thumbnail_url: hit.thumbnail_url,
        parent_source_id: source.id,
      });
      await kickQueue();
      setMessage(`Queued “${entry.title}” for download.`);
      await loadCore();
      // Selective add already syncs in the background — poll the DB, don't re-checkSource.
      const pollId = ++previewPollGen.current;
      for (let i = 0; i < 10; i++) {
        if (previewPollGen.current !== pollId) return;
        const vids = await loadAlbumTracks(created.id);
        if (previewPollGen.current !== pollId) return;
        if (vids.some((v) => v.video_id === entry.video_id)) break;
        await new Promise((r) => setTimeout(r, 700));
      }
      if (previewPollGen.current !== pollId) return;
      setExpandedKeys((prev) => new Set(prev).add(key));
    } catch (err) {
      setPreviewPicked((prev) => {
        const next = { ...prev };
        const set = new Set(next[key] || []);
        set.delete(entry.video_id);
        next[key] = set;
        return next;
      });
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const renderTracks = (vids: Video[]) => {
    if (!vids.length) {
      return <p className="muted track-empty">No episodes yet — refresh or monitor this season.</p>;
    }
    return (
      <EpisodeTable>
        {vids.map((v, i) => (
          <TrackMonitorRow
            key={v.id}
            index={vids.length - i}
            title={v.title}
            status={v.status}
            published={v.published_at ? new Date(v.published_at).toLocaleDateString() : null}
            watched={v.watched}
            checked={trackIsMonitored(v.status)}
            busy={busyKey === `v-${v.id}`}
            onToggle={() => void toggleTrack(v)}
          />
        ))}
      </EpisodeTable>
    );
  };

  const renderPreviewEntries = (
    hit: SearchHit,
    key: string,
    entries: PlaylistEntryPreview[] | undefined,
  ) => {
    if (previewLoading[key]) {
      return <p className="muted track-empty">Loading episodes…</p>;
    }
    if (!entries) {
      return <p className="muted track-empty">Loading episodes…</p>;
    }
    if (!entries.length) {
      return <p className="muted track-empty">No videos found in this playlist.</p>;
    }
    const sorted = [...entries].sort((a, b) => {
      const ta = a.published_at ? Date.parse(a.published_at) : NaN;
      const tb = b.published_at ? Date.parse(b.published_at) : NaN;
      if (!Number.isNaN(ta) && !Number.isNaN(tb)) return tb - ta;
      if (!Number.isNaN(ta)) return -1;
      if (!Number.isNaN(tb)) return 1;
      return 0;
    });
    const picked = previewPicked[key] || new Set<string>();
    return (
      <>
        <p className="muted track-empty" style={{ marginBottom: "0.5rem" }}>
          Tick an episode to download it, or monitor the playlist for all.
        </p>
        <EpisodeTable>
          {sorted.map((e, i) => (
            <TrackMonitorRow
              key={e.video_id}
              index={sorted.length - i}
              title={e.title}
              status={picked.has(e.video_id) ? "wanted" : "available"}
              published={e.published_at ? new Date(e.published_at).toLocaleDateString() : null}
              checked={picked.has(e.video_id)}
              busy={busyKey === `preview-${e.video_id}`}
              onToggle={() => {
                if (picked.has(e.video_id)) return;
                void downloadPreviewEpisode(hit, e);
              }}
            />
          ))}
        </EpisodeTable>
      </>
    );
  };

  const renameSelectable = useMemo(
    () => renameItems.filter((i) => i.needs_rename).map((i) => i.video_db_id),
    [renameItems],
  );

  const applyRename = async () => {
    if (!renameSelected.size) return;
    if (!window.confirm(`Rename ${renameSelected.size} file(s)?`)) return;
    setRenameBusy(true);
    setError(null);
    try {
      const result = await api.renameApply({ video_ids: [...renameSelected] });
      setMessage(
        `Renamed ${result.renamed}, skipped ${result.skipped}` +
          (result.errors.length ? ` · ${result.errors.length} error(s)` : ""),
      );
      if (result.errors.length) setError(result.errors.join("\n"));
      await loadRename(relatedSourceIds);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRenameBusy(false);
    }
  };

  if (loading && !source) {
    return <p className="muted">Loading…</p>;
  }

  if (!source) {
    return (
      <>
        <div className="error">{error || "Series not found"}</div>
        <Link className="btn" to="/">
          ← Library
        </Link>
      </>
    );
  }

  const isChannel = source.source_type === "channel";
  const kindLabel =
    source.media_type === "audio"
      ? source.source_type === "video"
        ? "Song"
        : "Music"
      : source.source_type === "video"
        ? "Video"
        : source.source_type === "playlist"
          ? "Playlist"
          : "Channel";
  const modeLabel =
    source.monitor_mode === "all"
      ? "All"
      : source.monitor_mode === "new"
        ? "Future"
        : source.monitor_mode === "none"
          ? "None"
          : "Video";
  const overview = (source.description || "").trim();
  const subscriberLabel = source.subscriber_count
    ? `${formatCompact(source.subscriber_count)} subscribers`
    : null;
  const lastCheckedLabel = source.last_checked
    ? `Checked ${new Date(source.last_checked).toLocaleString()}`
    : "Never checked";
  const seasonKeys = isChannel
    ? [...playlists.map((h) => h.id || h.url), "uploads"]
    : ["self"];
  const allSeasonsExpanded =
    seasonKeys.length > 0 && seasonKeys.every((k) => expandedKeys.has(k));

  return (
    <>
      <div className="page-toolbar series-page-toolbar">
        <button className="btn btn-ghost" type="button" onClick={() => navigate("/")}>
          ← Library
        </button>
        <div className="page-toolbar-spacer" />
        <button
          className="btn"
          type="button"
          disabled={busyKey === "refresh"}
          onClick={onRefresh}
          title="Check for new videos and refresh artwork"
        >
          Refresh &amp; Scan
        </button>
        <button
          className="btn"
          type="button"
          disabled={busyKey === "search" || source.monitor_mode === "video"}
          onClick={onSearchAll}
          title={
            source.monitor_mode === "video"
              ? "One-shot videos have nothing left to search"
              : "Queue only monitored (checked) missing episodes — not the whole catalog"
          }
        >
          Search Monitored
        </button>
        {source.wanted_count > 0 && (
          <button
            className="btn btn-ghost"
            type="button"
            disabled={busyKey === "ignore-wanted"}
            title="Ignore every Wanted episode for this series and cancel their downloads"
            onClick={() => {
              if (
                !window.confirm(
                  `Ignore all ${source.wanted_count} Wanted episode(s) for ${source.title}?\n\n` +
                    `They will not download again unless you Retry / check them again.`,
                )
              ) {
                return;
              }
              void runToolbar(
                "ignore-wanted",
                async () => {
                  await api.ignoreWanted(source.id);
                },
                `Ignored Wanted episodes for ${source.title}.`,
              );
            }}
          >
            Ignore Wanted ({source.wanted_count})
          </button>
        )}
        <button
          className="btn"
          type="button"
          onClick={() => {
            setIxQuery(source.title);
            setIxOpen(true);
            setIxResults([]);
          }}
          title="Interactive Search — find related YouTube videos"
        >
          Interactive Search
        </button>
        {source.monitor_mode === "video" && (
          <span className="muted" style={{ fontSize: "0.82rem", alignSelf: "center" }}>
            One-shot — Search Monitored not available
          </span>
        )}
        <button
          className="btn"
          type="button"
          onClick={() => setTab("rename")}
          title="Preview and apply Plex-friendly file renames for this series"
        >
          Preview Rename{renameNeeds > 0 ? ` (${renameNeeds})` : ""}
        </button>
        <button
          className="btn"
          type="button"
          onClick={() => setTab("history")}
          title="Download history for this series"
        >
          History
        </button>
        <button className="btn" type="button" onClick={openEdit} title="Edit monitoring & quality">
          Edit
        </button>
        <button
          className="btn btn-danger"
          type="button"
          disabled={busyKey === "delete"}
          onClick={onDelete}
        >
          Delete
        </button>
      </div>

      {error && (
        <div className="error" style={{ whiteSpace: "pre-wrap" }}>
          {error}
        </div>
      )}
      {message && <div className="success">{message}</div>}

      {posterOpen && <PosterPicker source={source} onChange={setSource} onClose={closePoster} />}

      <section
        className="series-hero"
        style={{
          backgroundImage: `linear-gradient(90deg, rgba(10,16,20,0.92) 0%, rgba(10,16,20,0.72) 45%, rgba(10,16,20,0.55) 100%), url(${api.fanartUrl(source.id, source.fanart_path || posterKey(source))})`,
        }}
      >
        <div className="series-hero-inner">
          <button
            type="button"
            className="channel-hero-art channel-hero-art-button"
            onClick={() => setPosterOpen(true)}
            title="Change poster"
            aria-label="Change poster"
          >
            {source.poster_path ? (
              <img src={api.posterUrl(source.id, posterKey(source))} alt="" />
            ) : (
              <div className="poster-card-placeholder">No poster</div>
            )}
            <span className="channel-hero-art-edit">Change poster</span>
          </button>
          <div className="channel-hero-body">
            <h1 className="series-hero-title">{source.title}</h1>
            <div className="series-hero-meta muted">
              <span>{kindLabel}</span>
              {subscriberLabel && (
                <>
                  <span>·</span>
                  <span>{subscriberLabel}</span>
                </>
              )}
              <span>·</span>
              <span>
                {source.downloaded_count}/{source.video_count || "—"} on disk
              </span>
              {source.wanted_count > 0 && (
                <>
                  <span>·</span>
                  <span>{source.wanted_count} wanted</span>
                </>
              )}
              {isChannel && (source.nested_playlist_count || 0) > 0 && (
                <>
                  <span>·</span>
                  <span>
                    {source.nested_playlist_count}{" "}
                    {source.nested_playlist_count === 1 ? "playlist" : "playlists"}
                  </span>
                </>
              )}
              <span>·</span>
              <span>{lastCheckedLabel}</span>
            </div>
            <div className="series-info-labels">
              <span className="info-label mono" title={source.folder_name}>
                {source.folder_name}
              </span>
              <span className="info-label">
                {qualityLabel(source.quality, source.media_type)}
              </span>
              <span className="info-label">{uploadsMonitored ? "Monitored" : "Unmonitored"}</span>
              <span className="info-label">{source.media_type === "audio" ? "Music" : "Video"}</span>
              <span className="info-label">Monitor: {modeLabel}</span>
            </div>
            {overview ? (
              <>
                <p
                  className={`series-hero-blurb muted${overviewOpen ? "" : " series-hero-blurb-clamp"}`}
                >
                  {overview}
                </p>
                {overview.length > 320 && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-tiny"
                    onClick={() => setOverviewOpen((v) => !v)}
                  >
                    {overviewOpen ? "Show less" : "Show more"}
                  </button>
                )}
              </>
            ) : (
              <p className="series-hero-blurb muted">
                {source.description == null
                  ? "Loading channel details from YouTube…"
                  : `No description on YouTube for this ${isChannel ? "channel" : "playlist"}.`}
              </p>
            )}
          </div>
        </div>
      </section>

      <div className="tabs" role="tablist">
        {(
          [
            ["episodes", "Episodes"],
            ["history", "History"],
            ["rename", "Rename"],
          ] as const
        ).map(([idTab, label]) => (
          <button
            key={idTab}
            type="button"
            role="tab"
            className={`tab ${tab === idTab ? "active" : ""}`}
            aria-selected={tab === idTab}
            onClick={() => setTab(idTab)}
          >
            {label}
            {idTab === "rename" && renameNeeds > 0 ? ` (${renameNeeds})` : ""}
          </button>
        ))}
      </div>

      {source && !source.initialized && (
        <div className="panel" style={{ marginBottom: "0.75rem" }}>
          <p className="muted" style={{ margin: 0 }}>
            Importing catalog in the background… episodes will appear here shortly. Downloads
            continue in Activity without blocking this page.
          </p>
        </div>
      )}

      {tab === "episodes" &&
        (isChannel ? (
          <section className="panel seasons-panel">
            <div className="section-head">
              <h2>Seasons</h2>
              <button
                className="btn btn-ghost"
                type="button"
                onClick={() => {
                  if (allSeasonsExpanded) collapseAllSeasons();
                  else void expandAllSeasons();
                }}
              >
                {allSeasonsExpanded ? "Collapse All" : "Expand All"}
              </button>
            </div>
            <div className="season-list">
              {loadingPlaylists && <p className="muted">Loading playlists…</p>}

              {playlists.map((hit) => {
                const existing = findExistingPlaylist(allSources, hit);
                const key = hit.id || hit.url;
                const monitored = Boolean(existing?.enabled);
                const tracks = existing ? albumTracks[existing.id] : undefined;
                const downloaded = existing?.downloaded_count ?? 0;
                const preview = previewEntries[key];
                const total =
                  existing?.video_count ||
                  hit.video_count ||
                  tracks?.length ||
                  preview?.length ||
                  0;
                return (
                  <AlbumMonitorRow
                    key={key}
                    title={hit.title}
                    downloaded={downloaded}
                    total={total || 0}
                    detail={albumSubtitle(hit, existing)}
                    monitored={monitored}
                    busy={busyKey === hit.url || Boolean(previewLoading[key])}
                    expanded={expandedKeys.has(key)}
                    onToggleMonitor={() => void togglePlaylistMonitor(hit, existing)}
                    onToggleExpand={() => {
                      void toggleExpand(key, existing || undefined, hit.url);
                    }}
                  >
                    {existing && tracks != null
                      ? renderTracks(tracks)
                      : renderPreviewEntries(hit, key, preview)}
                  </AlbumMonitorRow>
                );
              })}

              <AlbumMonitorRow
                title="Uploads"
                downloaded={uploadVideosVisible.filter((v) => v.status === "downloaded").length}
                total={uploadVideosVisible.length}
                detail={
                  playlistOwnedIds.size
                    ? `Hiding ${playlistOwnedIds.size} already in playlists`
                    : source.wanted_count
                      ? `${source.wanted_count} wanted`
                      : undefined
                }
                monitored={uploadsMonitored}
                busy={busyKey === "uploads-mon"}
                expanded={expandedKeys.has("uploads")}
                onToggleMonitor={() => void toggleUploadsMonitor()}
                onToggleExpand={() => void toggleExpand("uploads")}
              >
                {renderTracks(uploadVideosVisible)}
              </AlbumMonitorRow>
            </div>
          </section>
        ) : (
          <section className="panel seasons-panel">
            <div className="section-head">
              <h2>Episodes</h2>
              <span className="muted">
                {source.downloaded_count}/{source.video_count || 0} on disk
              </span>
            </div>
            <div className="season-list">
              <AlbumMonitorRow
                title={source.title}
                downloaded={source.downloaded_count}
                total={source.video_count || uploadVideos.length}
                monitored={uploadsMonitored}
                busy={busyKey === "uploads-mon"}
                expanded={expandedKeys.has("self")}
                onToggleMonitor={() => void toggleUploadsMonitor()}
                onToggleExpand={() => void toggleExpand("self")}
              >
                {renderTracks(uploadVideos)}
              </AlbumMonitorRow>
            </div>
          </section>
        ))}

      {tab === "history" && (
        <section className="panel table-wrap">
          {historyLoading && <p className="muted">Loading history…</p>}
          <table>
            <thead>
              <tr>
                <th>Episode</th>
                <th>Status</th>
                <th>Progress</th>
                <th>When</th>
              </tr>
            </thead>
            <tbody>
              {historyJobs.map((job) => (
                <tr key={job.id}>
                  <td>
                    <div>{job.video_title || `Video #${job.video_id}`}</div>
                    <div className="muted mono">{job.youtube_id}</div>
                    {job.error && (
                      <div className="error" style={{ marginTop: 6 }}>
                        {job.error}
                      </div>
                    )}
                  </td>
                  <td>
                    <span className={`badge ${job.status}`}>{job.status}</span>
                  </td>
                  <td className="mono muted">
                    {job.status === "downloading" || job.status === "queued"
                      ? `${(Number(job.progress) || 0).toFixed(0)}%`
                      : "—"}
                  </td>
                  <td className="mono muted">
                    {job.finished_at || job.started_at || job.created_at
                      ? new Date(
                          job.finished_at || job.started_at || job.created_at,
                        ).toLocaleString()
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!historyLoading && !historyJobs.length && (
            <p className="muted">No download history for this series yet.</p>
          )}
        </section>
      )}

      {tab === "rename" && (
        <section className="panel">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
            <p className="muted" style={{ margin: 0 }}>
              Organize files for this series ·{" "}
              {renameNeeds ? `${renameNeeds} need renaming` : "all match pattern"} ·{" "}
              <span className="mono">
                {source.media_type === "audio"
                  ? "Artist / Title.ext (MusicBrainz tags)"
                  : source.naming_mode === "date"
                    ? "Channel / Season XX / Show - YYYY-MM-DD - Title [youtubeId].ext"
                    : "Channel / Season XX / Show - SxxExx - Title [youtubeId].ext"}
              </span>
            </p>
            <div className="row">
              {source.media_type !== "audio" && (
                <>
                  <button
                    className="btn"
                    type="button"
                    disabled={renameBusy}
                    title="Replace approximate catalog dates with real upload dates (downloaded episodes)"
                    onClick={() => {
                      void api
                        .refreshDates(source.id)
                        .then(() => setMessage("Fetching exact upload dates in the background…"))
                        .catch((err) => setError(err instanceof Error ? err.message : String(err)));
                    }}
                  >
                    Fetch exact dates
                  </button>
                  <button
                    className="btn"
                    type="button"
                    disabled={renameBusy}
                    onClick={() => {
                      setRenameBusy(true);
                      void api
                        .renumberPreview(source.id)
                        .then(setRenumber)
                        .catch((err) => setError(err instanceof Error ? err.message : String(err)))
                        .finally(() => setRenameBusy(false));
                    }}
                  >
                    Preview renumber
                  </button>
                </>
              )}
              <button
                className="btn"
                type="button"
                disabled={renameBusy}
                onClick={() => void loadRename(relatedSourceIds)}
              >
                Preview
              </button>
              <button
                className="btn btn-primary"
                type="button"
                disabled={renameBusy || renameSelected.size === 0}
                onClick={() => void applyRename()}
              >
                Rename {renameSelected.size || ""} selected
              </button>
            </div>
          </div>
          {renumber && (
            <div className="panel" style={{ margin: "0 0 1rem", background: "var(--bg)" }}>
              <p style={{ marginTop: 0 }}>
                Renumber oldest-first: <strong>{renumber.changed_count}</strong> episode number(s)
                change, <strong>{renumber.downloaded_changed_count}</strong> of them downloaded (those
                files get renamed; Plex watch state for them may reset once).
              </p>
              {renumber.changed_count > 0 && (
                <div className="table-wrap" style={{ maxHeight: 260, overflow: "auto" }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Title</th>
                        <th>Published</th>
                        <th>Old</th>
                        <th>New</th>
                      </tr>
                    </thead>
                    <tbody>
                      {renumber.items
                        .filter((i) => i.old_episode !== i.new_episode)
                        .map((i) => (
                          <tr key={i.video_db_id}>
                            <td>
                              {i.title}
                              {i.downloaded ? <span className="muted"> · on disk</span> : null}
                            </td>
                            <td className="mono">{i.published_at ? i.published_at.slice(0, 10) : "—"}</td>
                            <td className="mono">{i.old_episode != null ? `E${i.old_episode}` : "—"}</td>
                            <td className="mono">E{i.new_episode}</td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
              )}
              <div className="row" style={{ marginTop: "0.75rem" }}>
                <button className="btn" type="button" onClick={() => setRenumber(null)}>
                  Close
                </button>
                {renumber.changed_count > 0 && (
                  <button
                    className="btn btn-primary"
                    type="button"
                    disabled={renameBusy}
                    onClick={() => {
                      setRenameBusy(true);
                      void api
                        .renumberApply(source.id)
                        .then((r) => {
                          setRenumber(null);
                          setMessage(
                            `Renumbered ${r.renumbered} episode(s), renamed ${r.renamed} file(s)` +
                              (r.errors.length ? ` — ${r.errors.length} error(s)` : "") +
                              ".",
                          );
                          return loadRename(relatedSourceIds);
                        })
                        .catch((err) => setError(err instanceof Error ? err.message : String(err)))
                        .finally(() => setRenameBusy(false));
                    }}
                  >
                    Apply renumber + rename
                  </button>
                )}
              </div>
            </div>
          )}
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th style={{ width: 36 }}>
                    <input
                      type="checkbox"
                      checked={
                        renameSelectable.length > 0 &&
                        renameSelected.size === renameSelectable.length
                      }
                      onChange={() => {
                        setRenameSelected((prev) =>
                          prev.size === renameSelectable.length
                            ? new Set()
                            : new Set(renameSelectable),
                        );
                      }}
                      disabled={!renameSelectable.length}
                    />
                  </th>
                  <th>Title</th>
                  <th>Current</th>
                  <th>New</th>
                </tr>
              </thead>
              <tbody>
                {renameItems.map((item) => (
                  <tr key={item.video_db_id} className={item.needs_rename ? "" : "muted"}>
                    <td>
                      <input
                        type="checkbox"
                        disabled={!item.needs_rename}
                        checked={renameSelected.has(item.video_db_id)}
                        onChange={() => {
                          setRenameSelected((prev) => {
                            const next = new Set(prev);
                            if (next.has(item.video_db_id)) next.delete(item.video_db_id);
                            else next.add(item.video_db_id);
                            return next;
                          });
                        }}
                      />
                    </td>
                    <td>
                      <div>{item.title}</div>
                      <div className="muted mono" style={{ fontSize: "0.75rem" }}>
                        {item.youtube_id}
                      </div>
                    </td>
                    <td className="mono" style={{ fontSize: "0.72rem", wordBreak: "break-all" }}>
                      {item.current_path || "—"}
                    </td>
                    <td className="mono" style={{ fontSize: "0.72rem", wordBreak: "break-all" }}>
                      {item.new_path || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!renameItems.length && !renameBusy && (
              <p className="muted">No downloaded files to rename for this series yet.</p>
            )}
          </div>
        </section>
      )}

      {editOpen && (
        <div className="modal-backdrop" role="presentation" onClick={() => setEditOpen(false)}>
          <div
            className="modal-panel"
            role="dialog"
            aria-modal="true"
            aria-labelledby="edit-series-title"
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 480 }}
          >
            <div className="modal-header">
              <h2 id="edit-series-title">Edit series</h2>
              <button className="btn" type="button" onClick={() => setEditOpen(false)}>
                Close
              </button>
            </div>
            <div className="modal-body">
              <div className="field">
                <label htmlFor="edit-title">Title</label>
                <input
                  id="edit-title"
                  value={editTitle}
                  onChange={(e) => setEditTitle(e.target.value)}
                />
              </div>
              <label className="mode-option" style={{ marginBottom: "0.75rem" }}>
                <input
                  type="checkbox"
                  checked={editEnabled}
                  onChange={(e) => setEditEnabled(e.target.checked)}
                />
                <span>
                  <strong>Monitored</strong>
                  <small>Include this series in automatic checks.</small>
                </span>
              </label>
              <div className="field">
                <label htmlFor="edit-mode">Monitor</label>
                <select
                  id="edit-mode"
                  value={editMode}
                  onChange={(e) => setEditMode(e.target.value)}
                  disabled={source.monitor_mode === "video"}
                >
                  {source.monitor_mode === "video" ? (
                    <option value="video">One-shot video</option>
                  ) : (
                    <>
                      <option value="all">All — download catalog + future</option>
                      <option value="new">Future — new uploads only</option>
                      <option value="none">None — structure only</option>
                    </>
                  )}
                </select>
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  Same choices as Sonarr: the whole catalog, future uploads only, or none.
                </p>
              </div>
              {editMediaType !== "audio" && (
                <label className="mode-option" style={{ marginBottom: "0.75rem" }}>
                  <input type="checkbox" checked disabled readOnly />
                  <span>
                    <strong>Use season folder</strong>
                    <small>Episodes are always stored in Season XX folders.</small>
                  </span>
                </label>
              )}
              <div className="field">
                <label htmlFor="edit-quality">Quality profile</label>
                <select
                  id="edit-quality"
                  value={editQuality}
                  onChange={(e) => setEditQuality(e.target.value)}
                >
                  {qualityOptionsFor(editMediaType).map((o) => (
                    <option key={o.value || "default"} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="edit-media">Series type</label>
                <select
                  id="edit-media"
                  value={editMediaType}
                  onChange={(e) => {
                    const next = e.target.value;
                    setEditMediaType(next);
                    setEditQuality((q) => coerceQualityForMedia(q, next));
                  }}
                >
                  {MEDIA_TYPE_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="edit-folder">Path</label>
                {source.parent_source_id ? (
                  <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                    Seasons are stored in the channel folder
                    {(() => {
                      const parent = allSources.find((s) => s.id === source.parent_source_id);
                      return parent?.folder_name ? (
                        <>
                          {" "}
                          <span className="mono">{parent.folder_name}</span>
                        </>
                      ) : null;
                    })()}
                    . Open the channel and use Edit to rename it.
                  </p>
                ) : (
                  <>
                    <input
                      id="edit-folder"
                      value={editFolder}
                      onChange={(e) => setEditFolder(e.target.value)}
                    />
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                      Series folder under the library root. Saving moves the folder and renames
                      episode files, the same as Sonarr. \ / : * ? &quot; &lt; &gt; | are removed.
                    </p>
                  </>
                )}
              </div>
              <div className="field">
                <label htmlFor="edit-tags">Tags</label>
                <input
                  id="edit-tags"
                  value={editTags}
                  onChange={(e) => setEditTags(e.target.value)}
                  placeholder="cars, music, family"
                />
                <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                  Comma-separated labels for library filters.
                </p>
              </div>
              {source.monitor_mode !== "video" && (
                <>
                  <div className="field">
                    <label htmlFor="edit-skip-words">Skip titles containing</label>
                    <input
                      id="edit-skip-words"
                      value={editSkipWords}
                      onChange={(e) => setEditSkipWords(e.target.value)}
                      placeholder="trailer, teaser, live stream"
                    />
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                      Comma-separated words or phrases. Added to the list in Settings → Quality.
                    </p>
                  </div>
                  <div className="field">
                    <label htmlFor="edit-require-words">Only download titles containing</label>
                    <input
                      id="edit-require-words"
                      value={editRequireWords}
                      onChange={(e) => setEditRequireWords(e.target.value)}
                      placeholder="Leave empty to download everything"
                    />
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                      A title needs at least one of these. Both rules apply to uploads ytarr finds
                      automatically. Episodes you pick or retry yourself are still downloaded.
                    </p>
                  </div>
                </>
              )}
              {editMediaType !== "audio" && (
                <>
                  <h3 style={{ margin: "1rem 0 0.5rem" }}>YouTube</h3>
                  <div className="field">
                    <label htmlFor="edit-naming">Episode naming</label>
                    <select
                      id="edit-naming"
                      value={editPlex.naming_mode}
                      onChange={(e) =>
                        setEditPlex((p) => ({
                          ...p,
                          naming_mode: e.target.value as "episode" | "date",
                        }))
                      }
                    >
                      <option value="episode">Episode numbers — Show - S01E05 - Title</option>
                      <option value="date">Air date — Show - 2024-03-15 - Title</option>
                    </select>
                    <p className="muted" style={{ margin: "0.35rem 0 0", fontSize: "0.82rem" }}>
                      Date naming never needs renumbering, but Plex merges two uploads on the same
                      day into one episode.
                    </p>
                  </div>
                  <div className="field">
                    <label htmlFor="edit-codec">Video codec</label>
                    <select
                      id="edit-codec"
                      value={editPlex.video_codec}
                      onChange={(e) => setEditPlex((p) => ({ ...p, video_codec: e.target.value }))}
                    >
                      <option value="">Default (Settings)</option>
                      <option value="av1">AV1 → VP9 / H.265 → H.264</option>
                      <option value="h264">H.264 — plays everywhere (max 1080p)</option>
                      <option value="any">yt-dlp default</option>
                    </select>
                  </div>
                  <div className="field">
                    <label htmlFor="edit-container">Container</label>
                    <select
                      id="edit-container"
                      value={editPlex.container}
                      onChange={(e) => setEditPlex((p) => ({ ...p, container: e.target.value }))}
                    >
                      <option value="">Default (Settings)</option>
                      <option value="mkv">MKV</option>
                      <option value="mp4">MP4</option>
                    </select>
                  </div>
                  <div className="field">
                    <label htmlFor="edit-subs">Subtitles</label>
                    <select
                      id="edit-subs"
                      value={editPlex.subtitles}
                      onChange={(e) => setEditPlex((p) => ({ ...p, subtitles: e.target.value }))}
                    >
                      <option value="">Default (Settings)</option>
                      <option value="on">On</option>
                      <option value="off">Off</option>
                    </select>
                  </div>
                  <div className="row">
                    <div className="field grow">
                      <label htmlFor="edit-del-watched">Delete after watched (days)</label>
                      <input
                        id="edit-del-watched"
                        type="number"
                        min={0}
                        value={editPlex.delete_watched_days}
                        onChange={(e) =>
                          setEditPlex((p) => ({
                            ...p,
                            delete_watched_days: Math.max(0, Number(e.target.value) || 0),
                          }))
                        }
                      />
                    </div>
                    <div className="field grow">
                      <label htmlFor="edit-keep-last">Keep newest episodes</label>
                      <input
                        id="edit-keep-last"
                        type="number"
                        min={0}
                        value={editPlex.keep_last}
                        onChange={(e) =>
                          setEditPlex((p) => ({
                            ...p,
                            keep_last: Math.max(0, Number(e.target.value) || 0),
                          }))
                        }
                      />
                    </div>
                  </div>
                  <p className="muted" style={{ margin: "0 0 0.5rem", fontSize: "0.82rem" }}>
                    0 = off. Deleted episodes become Ignored so they aren&apos;t downloaded again.
                    Watched state comes from Plex (Settings → Connect). Preview what would be deleted
                    under Settings → Connect → Preview watch rules.
                  </p>
                </>
              )}
            </div>
            <div className="modal-footer" style={{ justifyContent: "space-between" }}>
              <button
                className="btn"
                type="button"
                onClick={() => {
                  setEditOpen(false);
                  onDelete();
                }}
              >
                Delete
              </button>
              <div className="row">
                <button className="btn" type="button" onClick={() => setEditOpen(false)}>
                  Cancel
                </button>
                <button
                  className="btn btn-primary"
                  type="button"
                  disabled={busyKey === "edit"}
                  onClick={() => void saveEdit()}
                >
                  Save
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {ixOpen && source && (
        <div className="modal-backdrop" role="presentation" onClick={() => setIxOpen(false)}>
          <div
            className="modal"
            role="dialog"
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 720 }}
          >
            <div className="modal-header">
              <h2>Interactive Search</h2>
              <button className="btn" type="button" onClick={() => setIxOpen(false)}>
                Close
              </button>
            </div>
            <div className="modal-body">
              <div className="row" style={{ gap: "0.5rem", marginBottom: "0.75rem" }}>
                <input
                  style={{ flex: 1 }}
                  value={ixQuery}
                  onChange={(e) => setIxQuery(e.target.value)}
                  placeholder="Search query"
                />
                <button
                  className="btn btn-primary"
                  type="button"
                  disabled={ixBusy}
                  onClick={() => void runInteractiveSearch()}
                >
                  Search
                </button>
              </div>
              {!ixResults.length && !ixBusy && (
                <p className="muted">Run a search to see YouTube results for this series.</p>
              )}
              <ul style={{ margin: 0, paddingLeft: "1.1rem", listStyle: "none" }}>
                {ixResults.map((r) => (
                  <li
                    key={r.id || r.url}
                    style={{
                      marginBottom: "0.55rem",
                      display: "flex",
                      gap: "0.5rem",
                      alignItems: "center",
                      flexWrap: "wrap",
                    }}
                  >
                    <a href={r.url} target="_blank" rel="noreferrer" style={{ flex: 1, minWidth: 0 }}>
                      {r.title}
                    </a>
                    {r.in_library && (
                      <span className={`badge ${r.library_status || "seen"}`}>
                        {r.library_status || "in library"}
                      </span>
                    )}
                    <button
                      className="btn btn-primary"
                      type="button"
                      disabled={ixBusy || !r.id || r.library_status === "downloaded"}
                      onClick={() => void grabInteractiveResult(r)}
                      title={
                        r.library_status === "downloaded"
                          ? "Already downloaded"
                          : "Queue this video for the series"
                      }
                    >
                      Grab
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      )}

      {deleteOpen && source && (
        <div className="modal-backdrop" role="presentation" onClick={() => setDeleteOpen(false)}>
          <div
            className="modal-panel"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-series-title"
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 480 }}
          >
            <div className="modal-header">
              <h2 id="delete-series-title">Delete series</h2>
              <button className="btn" type="button" onClick={() => setDeleteOpen(false)}>
                Close
              </button>
            </div>
            <div className="modal-body">
              <p style={{ marginTop: 0 }}>
                Remove <strong>{source.title}</strong> from the library?
                {(source.nested_playlist_count ?? 0) > 0
                  ? ` This also removes ${source.nested_playlist_count} nested playlist season${
                      (source.nested_playlist_count ?? 0) === 1 ? "" : "s"
                    }.`
                  : ""}
              </p>
              <label className="mode-option" style={{ marginBottom: 0 }}>
                <input
                  type="checkbox"
                  checked={deleteFiles}
                  onChange={(e) => setDeleteFiles(e.target.checked)}
                />
                <span>
                  <strong>Delete files</strong>
                  <small>
                    Also remove the channel folder, nested playlist folders, and downloaded
                    videos from disk (
                    <span className="mono">{source.folder_name}</span>).
                  </small>
                </span>
              </label>
            </div>
            <div className="modal-footer">
              <button className="btn" type="button" onClick={() => setDeleteOpen(false)}>
                Cancel
              </button>
              <button
                className="btn btn-danger"
                type="button"
                disabled={busyKey === "delete"}
                onClick={() => void confirmDelete()}
              >
                Delete
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
