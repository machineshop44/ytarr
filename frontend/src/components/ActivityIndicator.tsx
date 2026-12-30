import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Activity } from "../api";
import { toast, toastError } from "./Toasts";

const REFRESH_EVENT = "ytarr:activity";

/** Ask the indicator to refresh now, e.g. right after starting background work. */
export function refreshActivity() {
  window.dispatchEvent(new Event(REFRESH_EVENT));
}

function when(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function Bar({ value }: { value: number }) {
  return (
    <div className="progress">
      <span style={{ width: `${Math.min(100, Math.max(0, value))}%` }} />
    </div>
  );
}

export function ActivityIndicator({ ytdlpOk = true }: { ytdlpOk?: boolean }) {
  const [data, setData] = useState<Activity | null>(null);
  const [open, setOpen] = useState(false);
  const [working, setWorking] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  const inFlight = useRef(false);

  const load = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      setData(await api.activity());
    } catch {
      /* keep the last snapshot */
    } finally {
      inFlight.current = false;
    }
  }, []);

  const busy = Boolean(data && (data.tasks.length || data.downloads.length));
  const interval = open || busy ? 3000 : 10000;

  useEffect(() => {
    void load();
    const id = window.setInterval(() => {
      if (!document.hidden) void load();
    }, interval);
    const onRefresh = () => window.setTimeout(() => void load(), 300);
    window.addEventListener(REFRESH_EVENT, onRefresh);
    return () => {
      window.clearInterval(id);
      window.removeEventListener(REFRESH_EVENT, onRefresh);
    };
  }, [interval, load]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const act = async (fn: () => Promise<unknown>, message: string) => {
    setWorking(true);
    try {
      await fn();
      toast(message);
      await load();
    } catch (err) {
      toastError(err);
    } finally {
      setWorking(false);
    }
  };

  const problems = data ? (data.failed > 0 ? 1 : 0) + (ytdlpOk ? 0 : 1) + (data.downloads_paused ? 1 : 0) : 0;
  const first = data?.downloads[0];
  const progress = first ? Math.min(100, Math.max(0, first.progress)) : null;
  const circumference = 2 * Math.PI * 10;
  const label = busy ? "Activity: working" : problems ? "Activity: needs attention" : "Activity: idle";
  const close = () => setOpen(false);

  return (
    <div className="activity-indicator" ref={root}>
      <button
        type="button"
        className={`activity-button${busy ? " is-busy" : ""}`}
        aria-label={label}
        title={label}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
      >
        <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
          <circle className="activity-track" cx="12" cy="12" r="10" />
          {busy && (
            <circle
              className={`activity-ring${progress == null ? " is-spinning" : ""}`}
              cx="12"
              cy="12"
              r="10"
              strokeDasharray={circumference}
              strokeDashoffset={circumference * (1 - (progress == null ? 0.3 : Math.max(0.04, progress / 100)))}
            />
          )}
          <path className="activity-glyph" d="M7 12.5h2.2l1.3-3 2.4 5.5 1.4-2.5H17" />
        </svg>
        {problems > 0 && <span className="activity-dot" />}
      </button>
      {open && (
        <div className="activity-panel" role="dialog" aria-label="Activity">
          <div className="activity-panel-head">
            <strong>Activity</strong>
            <Link to="/activity/queue" onClick={close}>
              Open queue
            </Link>
          </div>
          {!data && <p className="muted">Loading…</p>}
          {data && !busy && <p className="muted activity-empty">Nothing is running.</p>}
          {data?.downloads.map((d) => (
            <div className="activity-item" key={`d${d.id}`}>
              <div className="activity-item-title" title={d.title}>
                Downloading {d.title}
              </div>
              <Bar value={d.progress} />
              <div className="muted activity-item-sub">
                {d.source_title} · {d.progress.toFixed(0)}%
              </div>
            </div>
          ))}
          {data?.tasks.map((t) => (
            <div className="activity-item" key={`t${t.id}`}>
              <div className="activity-item-title" title={t.label}>
                {t.label}
              </div>
              {t.total ? <Bar value={((t.done ?? 0) / t.total) * 100} /> : null}
              {t.detail && (
                <div className="muted activity-item-sub">
                  {t.total ? `${(t.done ?? 0) + 1} of ${t.total} · ` : ""}
                  {t.detail}
                </div>
              )}
            </div>
          ))}
          {data && data.queued > 0 && (
            <p className="muted activity-empty">
              {data.queued}
              {data.downloads.length ? " more" : ""} waiting in the queue.
            </p>
          )}
          {data && problems > 0 && (
            <div className="activity-problems">
              {!ytdlpOk && (
                <div className="activity-problem">
                  <span>yt-dlp is not working.</span>
                  <Link to="/system/updates" onClick={close}>
                    Updates
                  </Link>
                </div>
              )}
              {data.downloads_paused && (
                <div className="activity-problem">
                  <span>Downloads are paused.</span>
                  <button
                    type="button"
                    className="btn btn-tiny"
                    disabled={working}
                    onClick={() => void act(api.resumeQueue, "Downloads resumed.")}
                  >
                    Resume
                  </button>
                </div>
              )}
              {data.failed > 0 && (
                <div className="activity-problem">
                  <Link to="/wanted/failed" onClick={close}>
                    {data.failed} failed download{data.failed === 1 ? "" : "s"}
                  </Link>
                  <button
                    type="button"
                    className="btn btn-tiny"
                    disabled={working}
                    onClick={() => void act(api.retryFailedVideos, "Failed downloads queued again.")}
                  >
                    Retry all
                  </button>
                </div>
              )}
            </div>
          )}
          {data && (
            <div className="activity-foot muted">
              <span>Last checked: {when(data.last_checked)}</span>
              <span>Next check: {when(data.next_check)}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
