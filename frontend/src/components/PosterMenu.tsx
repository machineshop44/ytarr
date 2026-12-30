import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { api, type Source } from "../api";
import { refreshActivity } from "./ActivityIndicator";
import { toast, toastError } from "./Toasts";

export type PosterMenuState = { source: Source; x: number; y: number };

type Action = { id: string; label: string; run: () => void | Promise<void> };

export function PosterMenu({
  menu,
  onClose,
  onUpdated,
  onChangePoster,
}: {
  menu: PosterMenuState;
  onClose: () => void;
  onUpdated: (source: Source) => void;
  onChangePoster: (source: Source) => void;
}) {
  const navigate = useNavigate();
  const box = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState({ left: menu.x, top: menu.y });
  const { source } = menu;
  const oneShot = source.monitor_mode === "video";
  const monitored = source.enabled && source.monitor_mode !== "none" && !oneShot;

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const { width, height } = el.getBoundingClientRect();
    setPos({
      left: Math.max(8, Math.min(menu.x, window.innerWidth - width - 8)),
      top: Math.max(8, Math.min(menu.y, window.innerHeight - height - 8)),
    });
    el.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
  }, [menu]);

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" || e.key === "Tab") {
        onClose();
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const items = Array.from(box.current?.querySelectorAll<HTMLButtonElement>("button") ?? []);
        const at = items.indexOf(document.activeElement as HTMLButtonElement);
        const step = e.key === "ArrowDown" ? 1 : -1;
        items[(at + step + items.length) % items.length]?.focus();
      }
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onClose);
    window.addEventListener("scroll", onClose, true);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onClose);
      window.removeEventListener("scroll", onClose, true);
    };
  }, [onClose]);

  const actions: Action[] = [
    { id: "open", label: "Open", run: () => navigate(`/channel/${source.id}`) },
    {
      id: "refresh",
      label: "Check for new uploads",
      run: async () => {
        await api.checkSource(source.id);
        refreshActivity();
        toast(`Checking ${source.title} for new uploads.`);
      },
    },
  ];
  if (!oneShot) {
    actions.push({
      id: "search",
      label: "Search monitored",
      run: async () => {
        if (
          !window.confirm(
            `Search monitored episodes for ${source.title}?\n\nOnly Wanted and Failed episodes are queued.`,
          )
        ) {
          return;
        }
        await api.searchMonitoredSource(source.id);
        refreshActivity();
        toast(`Searching monitored episodes for ${source.title}.`);
      },
    });
    actions.push(
      monitored
        ? {
            id: "unmonitor",
            label: "Unmonitor",
            run: async () => {
              onUpdated(await api.patchSource(source.id, { enabled: false, monitor_mode: "none" }));
              toast(`${source.title} is no longer monitored.`);
            },
          }
        : {
            id: "monitor",
            label: "Monitor future uploads",
            run: async () => {
              onUpdated(await api.patchSource(source.id, { enabled: true, monitor_mode: "new" }));
              await api.checkSource(source.id);
              refreshActivity();
              toast(`Monitoring future uploads from ${source.title}.`);
            },
          },
    );
  }
  actions.push({ id: "poster", label: "Change poster…", run: () => onChangePoster(source) });
  if (/^https?:\/\//i.test(source.url)) {
    actions.push({
      id: "youtube",
      label: "Open on YouTube",
      run: () => {
        window.open(source.url, "_blank", "noopener,noreferrer");
      },
    });
  }

  return createPortal(
    <div
      ref={box}
      className="poster-menu"
      role="menu"
      aria-label={`Options for ${source.title}`}
      style={pos}
      onContextMenu={(e) => e.preventDefault()}
    >
      <div className="poster-menu-title">{source.title}</div>
      {actions.map((a) => (
        <button
          key={a.id}
          type="button"
          role="menuitem"
          onClick={() => {
            onClose();
            Promise.resolve()
              .then(a.run)
              .catch(toastError);
          }}
        >
          {a.label}
        </button>
      ))}
    </div>,
    document.body,
  );
}
