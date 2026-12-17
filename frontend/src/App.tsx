import { type FormEvent, useEffect, useState } from "react";
import {
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { DashboardPage } from "./pages/DashboardPage";
import { LibraryPage } from "./pages/LibraryPage";
import { ActivityPage } from "./pages/ActivityPage";
import { SettingsPage } from "./pages/SettingsPage";
import { AddNewPage } from "./pages/AddNewPage";
import { ChannelDetailPage } from "./pages/ChannelDetailPage";
import { SystemPage } from "./pages/SystemPage";
import { DiscoverPage } from "./pages/DiscoverPage";
import { LoginPage } from "./pages/LoginPage";
import { CalendarPage } from "./pages/CalendarPage";
import { StatisticsPage } from "./pages/StatisticsPage";
import { ManualImportPage } from "./pages/ManualImportPage";
import { TagsPage } from "./pages/TagsPage";
import { api, clearApiKey, type Dashboard } from "./api";
import { applyTheme, getStoredTheme, type ThemeId } from "./theme";
import {
  BrandMark,
  IconActivity,
  IconAdd,
  IconDashboard,
  IconDiscover,
  IconSettings,
  IconSystem,
  IconWanted,
} from "./icons";

function navClass({ isActive }: { isActive: boolean }) {
  return isActive ? "active" : undefined;
}

function childClass({ isActive }: { isActive: boolean }) {
  return `nav-child${isActive ? " active" : ""}`;
}

export default function App() {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [search, setSearch] = useState("");
  const [authChecking, setAuthChecking] = useState(true);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [authUser, setAuthUser] = useState<string | null>(null);
  const [theme, setTheme] = useState<ThemeId>(() => getStoredTheme());
  const [passwordWarning, setPasswordWarning] = useState<string | null>(null);
  const [navOpen, setNavOpen] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();

  const onThemeChange = (next: ThemeId) => {
    setTheme(next);
    applyTheme(next);
  };

  useEffect(() => {
    setNavOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!navOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNavOpen(false);
    };
    const onResize = () => {
      if (window.innerWidth > 1100) setNavOpen(false);
    };
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onResize);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onResize);
      document.body.style.overflow = previous;
    };
  }, [navOpen]);

  useEffect(() => {
    if (needsLogin || authChecking) return;
    let alive = true;
    const load = () => {
      void api
        .health()
        .then((health) => {
          if (!alive) return;
          const hit = (health.warnings || []).find((warning) =>
            /default home-stack password/i.test(warning),
          );
          setPasswordWarning(hit || null);
        })
        .catch(() => undefined);
    };
    load();
    const id = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [needsLogin, authChecking]);

  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const status = await api.authStatus();
        if (!alive) return;
        if (status.forms_required && !status.authenticated) {
          setNeedsLogin(true);
          setAuthUser(null);
        } else {
          setNeedsLogin(false);
          setAuthUser(status.username);
        }
      } catch {
        // Fail closed when we cannot confirm auth — avoid opening the UI unlocked
        if (alive) {
          setNeedsLogin(true);
          setAuthUser(null);
        }
      } finally {
        if (alive) setAuthChecking(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (needsLogin || authChecking) return;
    let alive = true;
    let inFlight = false;
    const load = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const d = await api.dashboard();
        if (alive) setDash(d);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        if (/unauthorized/i.test(msg)) {
          setNeedsLogin(true);
          setAuthUser(null);
        }
      } finally {
        inFlight = false;
      }
    };
    void load();
    const id = window.setInterval(() => {
      if (document.hidden) return;
      void load();
    }, 8000);
    const onVis = () => {
      if (!document.hidden) void load();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      alive = false;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [needsLogin, authChecking]);

  const queueBadge = dash && dash.queue_size > 0 ? dash.queue_size : null;
  const wantedBadge = dash && dash.wanted > 0 ? dash.wanted : null;
  const systemBadge =
    dash && (!dash.ytdlp_ok || dash.failed > 0)
      ? (!dash.ytdlp_ok ? 1 : 0) + dash.failed
      : null;

  const path = location.pathname;
  const seriesActive = path === "/" || path.startsWith("/channel");
  const wantedOpen = path.startsWith("/wanted");
  const settingsOpen = path.startsWith("/settings");
  const systemOpen = path.startsWith("/system");

  const onSearch = (e: FormEvent) => {
    e.preventDefault();
    const q = search.trim();
    if (!q) {
      navigate("/add");
      return;
    }
    const kind = /\s[-–—:]\s/.test(q) ? "video" : "channel";
    navigate(`/add?q=${encodeURIComponent(q)}&kind=${kind}`);
  };

  const onLogout = async () => {
    try {
      await api.logout();
    } catch {
      /* ignore */
    }
    clearApiKey();
    setNeedsLogin(true);
    setAuthUser(null);
    setDash(null);
  };

  if (authChecking) {
    return (
      <div className="login-shell">
        <p className="muted">Loading…</p>
      </div>
    );
  }

  if (needsLogin) {
    return (
      <LoginPage
        onLoggedIn={(username) => {
          setAuthUser(username);
          setNeedsLogin(false);
        }}
      />
    );
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <button
          type="button"
          className={`nav-toggle${navOpen ? " is-open" : ""}`}
          aria-label={navOpen ? "Close menu" : "Open menu"}
          aria-expanded={navOpen}
          aria-controls="app-nav"
          onClick={() => setNavOpen((open) => !open)}
        >
          <span className="nav-toggle-bars" />
        </button>
        <Link to="/" className="brand">
          <BrandMark size={28} />
          <div className="brand-text">
            <div className="brand-name">ytarr</div>
            <div className="brand-sub">v0.1.6.45</div>
          </div>
        </Link>
        <form className="topbar-search" onSubmit={onSearch}>
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search"
            aria-label="Search YouTube to add"
          />
        </form>
        <div className="topbar-actions">
          <div className="theme-switch" role="group" aria-label="Color theme">
            <button
              type="button"
              className={theme === "forest" ? "active" : undefined}
              onClick={() => onThemeChange("forest")}
            >
              Forest
            </button>
            <button
              type="button"
              className={theme === "youtube" ? "active" : undefined}
              onClick={() => onThemeChange("youtube")}
            >
              YouTube
            </button>
            <button
              type="button"
              className={theme === "teal" ? "active" : undefined}
              onClick={() => onThemeChange("teal")}
            >
              Teal
            </button>
          </div>
          {authUser && <span className="topbar-user">{authUser}</span>}
          <button className="btn btn-ghost" type="button" onClick={() => void onLogout()}>
            Log out
          </button>
        </div>
      </header>
      {passwordWarning && (
        <div className="security-banner" role="status">
          <span>{passwordWarning}</span>
          <Link to="/settings/general">Change password</Link>
        </div>
      )}
      {navOpen && (
        <button type="button" className="nav-backdrop" aria-label="Close menu" onClick={() => setNavOpen(false)} />
      )}
      <div className="app-frame">
      <aside id="app-nav" className={`sidebar${navOpen ? " is-open" : ""}`}>
        <nav className="nav" onClick={() => setNavOpen(false)}>
          <div className="nav-section">Media</div>
          <NavLink to="/" className={() => (seriesActive ? "active" : undefined)}>
            <span className="nav-icon">
              <IconDashboard />
            </span>
            <span>Series</span>
          </NavLink>
          <NavLink to="/add" className={navClass}>
            <span className="nav-icon">
              <IconAdd />
            </span>
            <span>Add New</span>
          </NavLink>
          <NavLink to="/import" className={navClass}>
            <span className="nav-icon" aria-hidden="true" />
            <span>Library Import</span>
          </NavLink>
          <NavLink to="/calendar" className={navClass}>
            <span className="nav-icon">
              <IconActivity />
            </span>
            <span>Calendar</span>
          </NavLink>
          <NavLink to="/statistics" className={navClass}>
            <span className="nav-icon" aria-hidden="true" />
            <span>Statistics</span>
          </NavLink>
          <NavLink to="/discover" className={navClass}>
            <span className="nav-icon">
              <IconDiscover />
            </span>
            <span>Discover</span>
          </NavLink>
          <NavLink to="/wanted" className={navClass}>
            <span className="nav-icon">
              <IconWanted />
            </span>
            <span>Wanted</span>
            {wantedBadge != null && <span className="nav-badge">{wantedBadge}</span>}
          </NavLink>
          {wantedOpen && (
            <>
              <NavLink to="/wanted" end className={childClass}>
                <span>Missing</span>
              </NavLink>
              <NavLink to="/wanted/cutoff" className={childClass}>
                <span>Cutoff Unmet</span>
              </NavLink>
              <NavLink to="/wanted/failed" className={childClass}>
                <span>Failed</span>
              </NavLink>
              <NavLink to="/wanted/ignored" className={childClass}>
                <span>Ignored</span>
              </NavLink>
            </>
          )}

          <div className="nav-section">Activity</div>
          <NavLink to="/activity/queue" className={navClass}>
            <span className="nav-icon">
              <IconActivity />
            </span>
            <span>Queue</span>
            {queueBadge != null && <span className="nav-badge nav-badge-info">{queueBadge}</span>}
          </NavLink>
          <NavLink to="/activity/history" className={navClass}>
            <span className="nav-icon" aria-hidden="true" />
            <span>History</span>
          </NavLink>
          <NavLink to="/activity/blocklist" className={navClass}>
            <span className="nav-icon" aria-hidden="true" />
            <span>Blocklist</span>
          </NavLink>

          <NavLink to="/settings/mediamanagement" className={() => (settingsOpen ? "active" : undefined)}>
            <span className="nav-icon">
              <IconSettings />
            </span>
            <span>Settings</span>
          </NavLink>
          {settingsOpen && (
            <>
              <NavLink to="/settings/mediamanagement" className={childClass}>
                <span>Media Management</span>
              </NavLink>
              <NavLink to="/settings/quality" className={childClass}>
                <span>Quality</span>
              </NavLink>
              <NavLink to="/settings/downloadclients" className={childClass}>
                <span>Download Clients</span>
              </NavLink>
              <NavLink to="/settings/connect" className={childClass}>
                <span>Connect</span>
              </NavLink>
              <NavLink to="/settings/tags" className={childClass}>
                <span>Tags</span>
              </NavLink>
              <NavLink to="/settings/general" className={childClass}>
                <span>General</span>
              </NavLink>
            </>
          )}

          <NavLink to="/system" className={() => (systemOpen ? "active" : undefined)}>
            <span className="nav-icon">
              <IconSystem />
            </span>
            <span>System</span>
            {systemBadge != null && (
              <span className="nav-badge nav-badge-danger">{systemBadge}</span>
            )}
          </NavLink>
          {systemOpen && (
            <>
              <NavLink to="/system" end className={childClass}>
                <span>Status</span>
                {systemBadge != null && (
                  <span className="nav-badge nav-badge-danger">{systemBadge}</span>
                )}
              </NavLink>
              <NavLink to="/system/rootfolders" className={childClass}>
                <span>Root Folders</span>
              </NavLink>
              <NavLink to="/system/tasks" className={childClass}>
                <span>Tasks</span>
              </NavLink>
              <NavLink to="/system/backup" className={childClass}>
                <span>Backup</span>
              </NavLink>
              <NavLink to="/system/updates" className={childClass}>
                <span>Updates</span>
              </NavLink>
              <NavLink to="/system/logs" className={childClass}>
                <span>Log</span>
              </NavLink>
            </>
          )}
        </nav>
        <div className="sidebar-footer">
          <div className="sidebar-tools">
            <div className="theme-switch" role="group" aria-label="Color theme">
              <button
                type="button"
                className={theme === "forest" ? "active" : undefined}
                onClick={() => onThemeChange("forest")}
              >
                Forest
              </button>
              <button
                type="button"
                className={theme === "youtube" ? "active" : undefined}
                onClick={() => onThemeChange("youtube")}
              >
                YouTube
              </button>
              <button
                type="button"
                className={theme === "teal" ? "active" : undefined}
                onClick={() => onThemeChange("teal")}
              >
                Teal
              </button>
            </div>
            {authUser && <div className="muted sidebar-user">{authUser}</div>}
            <button className="btn" type="button" onClick={() => void onLogout()}>
              Log out
            </button>
          </div>
          <div className="muted sidebar-user">ytarr v0.1.6.45</div>
        </div>
      </aside>
        <main className="main">
          <Routes>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/channel/:sourceId" element={<ChannelDetailPage key={location.pathname} />} />
            <Route path="/add" element={<AddNewPage />} />
            <Route path="/discover" element={<DiscoverPage />} />
            <Route path="/sources" element={<Navigate to="/" replace />} />
            <Route path="/statistics" element={<StatisticsPage />} />
            <Route path="/rename" element={<Navigate to="/" replace />} />
            <Route path="/wanted" element={<LibraryPage defaultStatus="wanted" />} />
            <Route path="/wanted/cutoff" element={<LibraryPage defaultStatus="cutoff" />} />
            <Route path="/wanted/failed" element={<LibraryPage defaultStatus="failed" />} />
            <Route path="/wanted/ignored" element={<LibraryPage defaultStatus="ignored" />} />
            <Route path="/library" element={<Navigate to="/wanted" replace />} />
            <Route path="/activity" element={<Navigate to="/activity/queue" replace />} />
            <Route path="/activity/queue" element={<ActivityPage tab="queue" />} />
            <Route path="/activity/history" element={<ActivityPage tab="history" />} />
            <Route path="/activity/blocklist" element={<ActivityPage tab="blocklist" />} />
            <Route path="/calendar" element={<CalendarPage />} />
            <Route path="/import" element={<ManualImportPage />} />
            <Route path="/queue" element={<Navigate to="/activity/queue" replace />} />
            <Route path="/settings" element={<Navigate to="/settings/mediamanagement" replace />} />
            <Route
              path="/settings/mediamanagement"
              element={<SettingsPage section="mediamanagement" />}
            />
            <Route path="/settings/quality" element={<SettingsPage section="quality" />} />
            <Route
              path="/settings/downloadclients"
              element={<SettingsPage section="downloadclients" />}
            />
            <Route path="/settings/connect" element={<SettingsPage section="connect" />} />
            <Route path="/settings/tags" element={<TagsPage />} />
            <Route path="/settings/general" element={<SettingsPage section="general" />} />
            <Route path="/system" element={<SystemPage section="status" />} />
            <Route path="/system/rootfolders" element={<SystemPage section="rootfolders" />} />
            <Route path="/system/tasks" element={<SystemPage section="tasks" />} />
            <Route path="/system/backup" element={<SystemPage section="backup" />} />
            <Route path="/system/updates" element={<SystemPage section="updates" />} />
            <Route path="/system/logs" element={<SystemPage section="logs" />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
