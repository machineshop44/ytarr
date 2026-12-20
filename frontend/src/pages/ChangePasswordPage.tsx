import { type FormEvent, useState } from "react";
import { api } from "../api";
import { BrandMark } from "../icons";

type Props = {
  username: string | null;
  onDone: () => void;
};

/** Shown only on a fresh install that still has its random one-time password. */
export function ChangePasswordPage({ username, onDone }: Props) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const mismatch = confirm.length > 0 && next !== confirm;
  const tooShort = next.length > 0 && next.length < 10;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (next !== confirm) {
      setError("New passwords do not match");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.changePassword(current, next);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-shell">
      <form className="login-panel" onSubmit={(e) => void onSubmit(e)}>
        <div className="login-brand">
          <BrandMark size={42} />
        </div>
        <p className="login-kicker">Choose a new password</p>
        <p className="muted" style={{ marginTop: 0, fontSize: "0.85rem" }}>
          {username ? `Signed in as ${username}. ` : ""}
          This install started with a one-time password (see
          <span className="mono"> FIRST-RUN-PASSWORD.txt </span>
          in the ytarr data folder). Set your own now.
        </p>
        {error && <div className="error">{error}</div>}
        <div className="field">
          <label htmlFor="cp-current">One-time password</label>
          <input
            id="cp-current"
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            disabled={busy}
            autoFocus
          />
        </div>
        <div className="field">
          <label htmlFor="cp-new">New password (10+ characters)</label>
          <input
            id="cp-new"
            type="password"
            autoComplete="new-password"
            value={next}
            onChange={(e) => setNext(e.target.value)}
            disabled={busy}
          />
          {tooShort && <p className="muted" style={{ margin: "0.3rem 0 0" }}>At least 10 characters.</p>}
        </div>
        <div className="field">
          <label htmlFor="cp-confirm">Confirm new password</label>
          <input
            id="cp-confirm"
            type="password"
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            disabled={busy}
          />
          {mismatch && <p className="muted" style={{ margin: "0.3rem 0 0" }}>Passwords do not match.</p>}
        </div>
        <button
          className="btn btn-primary"
          type="submit"
          disabled={busy || !current || next.length < 10 || next !== confirm}
        >
          {busy ? "Saving…" : "Set password"}
        </button>
      </form>
    </div>
  );
}
