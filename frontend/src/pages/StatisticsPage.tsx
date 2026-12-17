import { useEffect, useState } from "react";
import { api, type Dashboard } from "../api";

export function StatisticsPage() {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    void api
      .dashboard()
      .then((row) => {
        if (alive) setDash(row);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      alive = false;
    };
  }, []);

  const cards: { label: string; value: string }[] = dash
    ? [
        { label: "Series", value: String(dash.sources) },
        { label: "Monitored", value: String(dash.enabled_sources) },
        { label: "Unmonitored", value: String(Math.max(0, dash.sources - dash.enabled_sources)) },
        { label: "Episodes", value: String(dash.videos) },
        { label: "Files", value: String(dash.downloaded) },
        { label: "Missing", value: String(dash.wanted) },
        { label: "Queue", value: String(dash.queue_size) },
        { label: "Downloading", value: String(dash.downloading) },
        { label: "Failed", value: String(dash.failed) },
      ]
    : [];

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Statistics</h1>
          <p>Library counts for this ytarr instance.</p>
        </div>
      </div>
      {error && <div className="error">{error}</div>}
      {!dash && !error && <p className="muted">Loading…</p>}
      {dash && (
        <div className="stats">
          {cards.map((card) => (
            <div className="stat" key={card.label}>
              <div className="stat-label">{card.label}</div>
              <div className="stat-value">{card.value}</div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
