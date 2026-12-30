import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, posterKey, type Source, type Video } from "../api";
import { refreshActivity } from "./ActivityIndicator";
import { toast } from "./Toasts";

const MAX_BYTES = 10 * 1024 * 1024;

export function PosterPicker({
  source,
  onChange,
  onClose,
}: {
  source: Source;
  onChange: (source: Source) => void;
  onClose: () => void;
}) {
  const [videos, setVideos] = useState<Video[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .videos({ source_id: source.id, limit: 60 })
      .then((rows) => {
        if (alive) setVideos(rows.filter((v) => /^[A-Za-z0-9_-]{11}$/.test(v.video_id)).slice(0, 24));
      })
      .catch(() => alive && setVideos([]));
    return () => {
      alive = false;
    };
  }, [source.id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  const run = async (key: string, fn: () => Promise<Source>, message: string) => {
    setBusy(key);
    setError(null);
    refreshActivity();
    try {
      onChange(await fn());
      toast(message);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(null);
    }
  };

  const onFile = (file: File | undefined) => {
    if (!file) return;
    if (file.size > MAX_BYTES) {
      setError("Images must be 10 MB or smaller.");
      return;
    }
    void run("upload", () => api.uploadPoster(source.id, file), `Poster updated for ${source.title}.`);
  };

  return createPortal(
    <div className="modal-backdrop" role="presentation" onClick={() => !busy && onClose()}>
      <div
        className="modal-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="poster-picker-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2 id="poster-picker-title">Change poster</h2>
          <button className="btn" type="button" disabled={Boolean(busy)} onClick={onClose}>
            Close
          </button>
        </div>
        <div className="modal-body">
          {error && <div className="error">{error}</div>}
          <div className="poster-picker-top">
            <div className="poster-picker-current">
              {source.poster_path ? (
                <img src={api.posterUrl(source.id, posterKey(source))} alt="Current poster" />
              ) : (
                <div className="poster-card-placeholder">No poster</div>
              )}
            </div>
            <div>
              <p style={{ marginTop: 0 }}>
                <strong>{source.title}</strong>
              </p>
              <p className="muted">
                Upload an image or pick a video thumbnail. Refreshing artwork keeps the poster you
                choose.
              </p>
              <input
                ref={fileRef}
                type="file"
                accept="image/jpeg,image/png,image/webp,image/gif,image/bmp"
                hidden
                onChange={(e) => {
                  onFile(e.target.files?.[0]);
                  e.target.value = "";
                }}
              />
              <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
                <button
                  className="btn btn-primary"
                  type="button"
                  disabled={Boolean(busy)}
                  onClick={() => fileRef.current?.click()}
                >
                  {busy === "upload" ? "Uploading…" : "Upload image"}
                </button>
                {source.custom_poster && (
                  <button
                    className="btn"
                    type="button"
                    disabled={Boolean(busy)}
                    onClick={() =>
                      void run("reset", () => api.resetPoster(source.id), `Restored YouTube artwork for ${source.title}.`)
                    }
                  >
                    {busy === "reset" ? "Restoring…" : "Use YouTube artwork"}
                  </button>
                )}
              </div>
            </div>
          </div>
          <h3>Video thumbnails</h3>
          {videos == null && <p className="muted">Loading…</p>}
          {videos?.length === 0 && <p className="muted">No videos are listed for this series yet.</p>}
          <div className="poster-picker-grid">
            {videos?.map((v) => (
              <button
                key={v.id}
                type="button"
                className={`poster-picker-thumb${busy === v.video_id ? " is-busy" : ""}`}
                disabled={Boolean(busy)}
                title={v.title}
                aria-label={`Use thumbnail from ${v.title}`}
                onClick={() =>
                  void run(
                    v.video_id,
                    () => api.choosePoster(source.id, v.video_id),
                    `Poster updated for ${source.title}.`,
                  )
                }
              >
                <img src={`https://i.ytimg.com/vi/${v.video_id}/mqdefault.jpg`} alt="" loading="lazy" />
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
