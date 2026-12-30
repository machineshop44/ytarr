import { useEffect, useState } from "react";

type Toast = { id: number; text: string; kind: "ok" | "error" };

let nextId = 1;
let listener: ((toast: Toast) => void) | null = null;

export function toast(text: string, kind: Toast["kind"] = "ok") {
  listener?.({ id: nextId++, text, kind });
}

export function toastError(err: unknown) {
  toast(err instanceof Error ? err.message : String(err), "error");
}

/** Copy text, falling back to a hidden textarea on plain-HTTP LAN addresses. */
export async function copyText(text: string, label: string) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const box = document.createElement("textarea");
      box.value = text;
      box.setAttribute("readonly", "");
      box.style.position = "fixed";
      box.style.opacity = "0";
      document.body.appendChild(box);
      box.select();
      const ok = document.execCommand("copy");
      box.remove();
      if (!ok) throw new Error("copy failed");
    }
    toast(`${label} copied.`);
  } catch {
    toast(`Could not copy. Select the ${label.toLowerCase()} and copy it yourself.`, "error");
  }
}

export function Toasts() {
  const [items, setItems] = useState<Toast[]>([]);

  useEffect(() => {
    const timers = new Set<number>();
    listener = (item) => {
      setItems((prev) => [...prev.slice(-3), item]);
      const timer = window.setTimeout(
        () => {
          timers.delete(timer);
          setItems((prev) => prev.filter((t) => t.id !== item.id));
        },
        item.kind === "error" ? 7000 : 3500,
      );
      timers.add(timer);
    };
    return () => {
      listener = null;
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, []);

  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => (
        <button
          key={t.id}
          type="button"
          className={`toast toast-${t.kind}`}
          onClick={() => setItems((prev) => prev.filter((x) => x.id !== t.id))}
        >
          {t.text}
        </button>
      ))}
    </div>
  );
}
