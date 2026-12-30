import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, type FolderListing } from "../api";

type Props = {
  title: string;
  start: string;
  onPick: (path: string) => void;
  onClose: () => void;
};

export function FolderPicker({ title, start, onPick, onClose }: Props) {
  const [list, setList] = useState<FolderListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);

  const open = useCallback(async (path: string, fallback = false) => {
    const mine = ++seq.current;
    setLoading(true);
    setError(null);
    try {
      const next = await api.browseFolders(path);
      if (mine !== seq.current) return;
      setList(next);
    } catch (err) {
      if (mine !== seq.current) return;
      if (fallback && path) {
        void open("");
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void open(start.trim(), true);
    // Only the initial path matters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return createPortal(
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <div
        className="modal-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="folder-picker-title"
        style={{ maxWidth: 560 }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2 id="folder-picker-title">{title}</h2>
          <button className="btn" type="button" onClick={onClose}>
            Close
          </button>
        </div>
        <div className="modal-body">
          <div className="folder-picker-head">
            <button
              className="btn"
              type="button"
              disabled={!list?.path || loading}
              onClick={() => void open(list?.parent ?? "")}
            >
              ↑ Up
            </button>
            <span className="mono folder-picker-path" title={list?.path}>
              {list ? list.path || "This PC" : "Loading…"}
            </span>
            {list?.path ? (
              <button className="btn btn-ghost" type="button" onClick={() => void open("")}>
                Drives
              </button>
            ) : null}
          </div>
          {error && <div className="error">{error}</div>}
          <ul className={`folder-picker-list${loading ? " is-loading" : ""}`}>
            {list?.folders.map((f) => (
              <li key={f.path}>
                <button type="button" onClick={() => void open(f.path)}>
                  <span aria-hidden="true">{list.path ? "📁" : "💽"}</span> {f.name}
                </button>
              </li>
            ))}
            {list?.path && !list.folders.length && (
              <li className="muted folder-picker-note">No folders inside this one.</li>
            )}
            {list?.truncated && (
              <li className="muted folder-picker-note">Only the first 1,000 folders are shown.</li>
            )}
          </ul>
        </div>
        <div className="modal-footer">
          <button className="btn" type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            type="button"
            disabled={!list?.path || loading}
            onClick={() => {
              if (list?.path) onPick(list.path);
              onClose();
            }}
          >
            Use this folder
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

/** A text input with a Browse button that opens the folder picker. */
export function FolderInput({
  id,
  title,
  value,
  onChange,
  placeholder,
  className,
}: {
  id: string;
  title: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  return (
    <div className="folder-input">
      <input
        id={id}
        className={className}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
      <button className="btn" type="button" onClick={() => setOpen(true)} aria-label={`Browse for ${title.toLowerCase()}`}>
        Browse…
      </button>
      {open && <FolderPicker title={title} start={value} onPick={onChange} onClose={close} />}
    </div>
  );
}
