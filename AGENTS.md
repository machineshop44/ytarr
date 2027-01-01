# ytarr agent guide and handoff

Last updated: 2026-12-29. Update the "Pending work" section whenever you finish or add work.

## What this repo is

- **ytarr** is a self-hosted, Sonarr-style manager for YouTube channels, playlists, and music. It downloads with yt-dlp and organizes files for Plex.
- The owner is Andrew. The GitHub remote is `machineshop44/ytarr` on `master`. **The repo is public.**
- Current release: **0.1.6.55** (tag `v0.1.6.55`). Nothing is uncommitted or half-built as of this writing.
- The live install runs on Andrew's Plex PC on port 8199. The development machine only has the source and an old, unused install. Diagnose the live app through its API or through notes from the agent on the Plex PC.
- Private details about the live install are in `G:\My Drive\audits\ytarr-agent-notes.md`. Keep those details out of this repo.

## Code map

| Area | Where |
| --- | --- |
| App startup, static files, favicons | `backend/app/main.py` |
| API routes | `backend/app/api/__init__.py` |
| Settings and defaults | `backend/app/config.py`, `config.example.yaml` |
| Request and response models | `backend/app/schemas.py` |
| Database models and migrations | `backend/app/models/__init__.py`, `backend/app/db.py` (`_ensure_sqlite_columns`) |
| Auth and security headers | `backend/app/auth.py`, `backend/app/web_security.py` |
| Monitoring, downloads, yt-dlp | `backend/app/services/monitor.py`, `downloader.py`, `ytdlp.py`, `incoming.py` |
| Scheduled jobs | `backend/app/services/scheduler.py` |
| Plex and watch rules | `backend/app/services/plex.py`, `plex_metadata.py`, `watch.py` |
| Tool updates | `backend/app/services/ytdlp_update.py`, `scripts/fetch-ffmpeg.ps1` |
| Tray app | `backend/tray_app.py` |
| UI | `frontend/src/` (`App.tsx`, `api.ts`, `pages/`, `components/`, `index.css`, `theme.ts`) |
| Packaging | `packaging/ytarr.spec`, `packaging/ytarr.iss`, `scripts/build-exe.ps1` |

The backend is FastAPI with SQLAlchemy and SQLite, APScheduler, and yt-dlp. The frontend is React and Vite. The Windows build is a PyInstaller folder wrapped by Inno Setup. Use Python 3.12 (`py -3.12`).

## Rules

### Repo and scope

- Keep the working copy in the Desktop folder `yt arr app`. Do not copy source into Google Drive. Drive holds installers and audit or handoff notes only.
- Never commit `config.yaml`, `data/`, databases, cookies, API keys, tokens, passwords, local machine paths, IP addresses, or large binaries. Tests use made-up credentials.
- Do not modify other apps' repos or data. You may read them for reference. To reach another app's agent, write a note in `G:\My Drive\audits\` and give Andrew a prompt to paste.
- Do not change git config. Commit with a one-shot identity: `git -c user.name="machineshop44" -c user.email="machineshop44@users.noreply.github.com" commit -m "..."`.
- Commit and push each finished release. Never force-push.

### Credentials and compatibility

- Do not change Andrew's existing usernames, passwords, or API keys, and do not nag him to change them. An existing `password_hash` must keep working after every upgrade. The one-time password flow (`data\FIRST-RUN-PASSWORD.txt`) applies to fresh installs only.
- Keep Arrs Hub and Arrs Hub Mobile working. They call ytarr with the `X-Api-Key` header. Preserve the CORS allowlist (localhost, private LAN, Capacitor, plus `cors_allowed_origins`) and the default bind of `0.0.0.0:8199`.
- `?apikey=` is accepted only on GET and HEAD for `/api/sources/{id}/poster` and `/fanart`. Every other route uses the header or the session cookie.
- Keep the security protections in place: the separate session secret in `data\session.secret`, the persisted login lockout, `trusted_proxies` for `X-Forwarded-For`, the CSP with a per-response nonce, the tool and cookie path validation, and the cookie upload size cap.
- New settings validation should grandfather values that are already saved, so an upgrade cannot break the running install.
- Recommend a VPN or an HTTPS reverse proxy for remote access.

### Product behavior

- Follow Sonarr's layout and naming where it makes sense. Pages do not need to be pixel-identical. Put YouTube-only options after the standard fields.
- Keep `[youtubeId]` at the end of video file names. ytarr and Media Home both identify videos by that ID.
- Episode numbers are assigned once, oldest first.
- Search Monitored queues only episodes that are already monitored and missing. Downloading a full catalog is a separate action.
- Video defaults: 1080p, codec order AV1, then VP9/H.265, then H.264, and an automatic container (MKV, or MP4 for H.264). Resolution always wins over codec.
- Music defaults to FLAC made from YouTube's best stream. The `aac` option copies YouTube's AAC into `.m4a`.
- Videos shorter than 120 seconds are skipped by default. Music is exempt.
- Title rules are off until words are added. Episodes the user picks or retries manually still download.
- Refreshing artwork keeps a custom poster.
- GET endpoints that list data should not change the database.
- ytarr works in the background. Do not open browser windows on the server for routine tasks. The tray app opens the UI only when the user starts it normally or chooses Open.
- Do not add book management to ytarr. Bookarr is a separate app.

### YouTube and downloads

- Prefer a Netscape `cookies.txt`, uploaded or pasted in Settings. yt-dlp no longer supports YouTube OAuth, and reading Chrome or Edge cookies usually fails on Windows.
- The saved cookie file is a live Google session. Never log it or return its contents.
- yt-dlp needs Node or Deno on PATH. The player clients are `default,-web_embedded` with a `tv_samsung` fallback (`_YT_PLAYER_CLIENTS` in `ytdlp.py`).
- Sign-in and bot-check failures are not retried automatically.
- Downloads land in `.ytarr-incoming` inside the library root and are then moved into place.
- A subtitle failure should not fail the video download.
- Tool updates are verified before use. The yt-dlp fallback must match the published `SHA2-256SUMS`. ffmpeg is pinned to a dated BtbN build and SHA-256 in both `ytdlp_update.py` and `scripts/fetch-ffmpeg.ps1`, so update both together.

### UI and themes

- Themes are `forest` (default), `youtube`, `teal` (light), and `dark-teal`. Keep the `teal` id so saved choices still load.
- Use `useTheme()` from `frontend/src/theme.ts` for any theme picker so the pickers stay in sync.
- Every theme needs a `frontend/public/favicon-<id>.png` and an entry in `_FAVICONS` in `backend/app/main.py`. `backend/tests/test_favicon_0_1_6_55.py` checks this.
- New files in `frontend/public/` must be served explicitly by the backend. Otherwise the single-page fallback returns HTML for them.
- Inline scripts need the CSP nonce from `_html_with_csp`.
- Keep the layout usable on phones. The sidebar becomes a drawer at 1100px and below.
- Show the version in the top bar, the sidebar footer, and the page title.

### Versioning and releases

1. Bump `VERSION` to the next number with no gaps (after 0.1.6.55 comes 0.1.6.56). `VERSION` is the only source. The build copies it into `frontend/package.json`, and the UI reads it through `frontend/src/version.ts`.
2. Add tests for the change and run `powershell -ExecutionPolicy Bypass -File scripts\test.ps1`. Add `-Audit` for a dependency check.
3. Verify UI changes in a browser.
4. Build with `powershell -ExecutionPolicy Bypass -File scripts\build-exe.ps1`. It takes about 10 minutes and copies the installer to `G:\My Drive\exe\`. Never pass `-NoCopyToDrive` unless Andrew asks. If a build dies after PyInstaller finished, resume with `-SkipFrontend -SkipPyInstaller`.
5. Write a sidecar named `ytarr-<version>-x64.exe.sha256.txt` next to the Drive installer. It contains only the uppercase SHA-256 followed by CRLF (66 bytes). Delete the previous version's sidecar.
6. Commit with a message ending in `(<version>).`, tag `v<version>`, and push `master` and the tag.
7. Report the Drive path and SHA-256, and remind Andrew to pause Arrs Hub before running Setup. Arrs Hub otherwise restarts ytarr during the install and Setup fails with access denied.

### Testing UI changes

Use an isolated instance so you do not touch real data:

1. Run `npm run build` in `frontend`.
2. Write a temporary `config.yaml` with `host: 127.0.0.1`, a spare port such as 8777, `data_dir`, `library_root`, and `music_library_root` inside a temp folder, `authentication_method: forms`, a test username, and `downloads_paused: true`.
3. Set the `CONFIG_PATH` environment variable to that file before importing `app`.
4. Set a test `password_hash` with `app.auth.hash_password`, set `password_change_required = False`, and save with `set_config`.
5. Disable the scheduler with `main.start_scheduler = lambda: None`. Otherwise the test instance may update `tools/` and remove `tools/ffmpeg/.gitkeep`.
6. Serve `main.app` with uvicorn. Startup can take more than 12 seconds. `/api/ping` answers when it is ready.
7. Stop the instance and delete the temp folder when done.

### Windows shell notes

- Use a file-editing tool or a temporary Python script for multiline edits. PowerShell string replacement often fails silently on CRLF files.
- Quote `v0.1.6.55^{commit}` in PowerShell.
- Run `npx tsc` only from `frontend`.

## Pending work

No approved feature is waiting to be built. The items below are follow-ups and options.

### 1. Review the Media Home link proposal

Media Home's agent wrote `G:\My Drive\audits\media-home-ytarr-link-proposal.md`. It lets ytarr ask Media Home to rescan and read watched videos, so delete-after-watched rules can work without Plex. Nothing is built.

- Answer the four open questions at the end of that proposal: paging for `/watched`, ignoring bulk-marked videos, music rescans, and the sync interval.
- Get Andrew's approval before building it. Both apps need changes.
- The ytarr side would touch `plex.notify_library_changed`, `scheduler._plex_watch_job`, `watch.py`, and the Connect settings.
- A failed or incomplete watch sync must never trigger deletions.

### 2. Confirm the tray menu in the installed app

Restart and Start with Windows were added in 0.1.6.54 and have not been clicked in an installed build. Check that Restart brings ytarr back without opening a browser, and that Start with Windows adds and removes the `ytarr` value under the current user's Run key. Leave Start with Windows off when Arrs Hub already starts ytarr.

### 3. Optional improvements that were set aside

Ask Andrew before starting these.

- **Separate secret storage.** `plex_token` and `connect_webhook_url` are stored in `config.yaml` and returned to the browser by the settings API. Moving them to a separate file and making them write-only needs a careful migration that keeps saved settings, the login, and the API key intact.
- **API key in the login response.** `POST /api/login` still returns the API key because the UI stores it. Removing it requires the UI to rely on the session cookie alone.
- **Standard *arr endpoints.** Bookarr and Media Home answer `/api/v3/system/status`, `health`, `diskspace`, and `queue`. ytarr has `/api/system/status` instead. Add these only if Arrs Hub wants one shared format.
- **Smoke test.** There is no script that starts a built copy and checks that it responds.
- **Long lists.** A "Show more" control for long lists was suggested and not added.
- **Windows service.** Running ytarr before anyone signs in was left out.
- **Music duplicates on disk.** Andrew asked to leave this alone during an earlier audit.

### 4. Housekeeping

- `README.md` is out of date in places. Its page table and notes describe an older UI, and it still says there is no backfill option.
- `G:\My Drive\audits\ytarr-latest-handoff.md` is an audit of 0.1.6.50 and 0.1.6.51. The problems it lists were fixed in 0.1.6.51 through 0.1.6.53. The security history is in `G:\My Drive\audits\pentest-prompts\1-ytarr.md`.
- The pinned ffmpeg build will age. Refresh the pin in a future release.

## Code audit + pen test findings (2026-12-30)

Scope/method: static, ground-up review of the tree at commit `9a9a79cc3f96a1e210517a6ff0b3e9c10ed4e0e2` (FastAPI backend in `backend/app/`, React UI in `frontend/src/`). This repo is public. No code was run, installed, or attacked live; no secret values are quoted. Counts: **Critical 1 · Important 5 · Minor 6**. What is already good: Forms auth with PBKDF2, persisted exponential lockout, trusted-proxy-aware client IP (`backend/app/auth.py:54-73,151-195`), separate session signing secret (`backend/app/auth.py:218-246`), CSP with per-response nonce (`backend/app/web_security.py:46-64`, `backend/app/main.py:231-237`), CORS allowlist, query-string API key restricted to poster/fanart GETs (`backend/app/auth.py:298-319`), executable/cookie path validation (`backend/app/services/path_policy.py`), checksum-verified yt-dlp/ffmpeg updates with rollback (`backend/app/services/ytdlp_update.py`), first-run random password, and security test files. No hardcoded secrets found in code; `config.yaml`/data/cookies are gitignored.

### Critical
1. **API key embedded in the page for unauthenticated visitors when Forms is off** — `backend/app/main.py:203-221`. If `authentication_method` is `none` (a supported setting, `backend/app/config.py:140-141`) or username/password are unset, `authenticated` is forced `True` and the SPA bootstrap includes the full API key for anyone who can load `/` — and the default bind is `0.0.0.0:8199` (`backend/app/config.py:45-48`). Impact: the API key, the only thing protecting the API in that mode (`backend/app/auth.py:359-370`), is handed to any LAN/WAN visitor; full control (settings, downloads, file rename/delete, backup restore) follows. Fix: never embed the API key unless a valid Forms session exists; in `none` mode require the key to be entered/stored by the client, or refuse `none` + non-loopback bind. Treat any key used in `none` mode on a reachable port as compromised and rotate it.

### Important
1. **Secrets in plaintext `config.yaml`, returned to the browser, and copied into backups** — Plex token, webhook URL, API key and password hash live in `config.yaml` (`backend/app/config.py:119-144`), `save_config` does not restrict the file ACL (`backend/app/config.py:220-223`), Settings API returns token/webhook/key (`backend/app/schemas.py:259-270`), login returns the API key which the UI stores in `localStorage` (`backend/app/api/__init__.py:362`, `frontend/src/api.ts:337-355`), and backups zip the whole config (`backend/app/services/backup.py:56-64`). Already noted in Pending work; restated with priority. Fix: separate ACL'd secrets file (like Bookarr/Media Home), write-only settings fields, cookie-only browser auth, and warn/encrypt on backup export.
2. **Backup restore is unbounded and unvalidated** — `backend/app/services/backup.py:94-142` copies `config.yaml` and any `*.db` member with no size cap, integrity check, or version check, while the app is live. Impact: a crafted/corrupt zip in the backups folder can fill the disk or plant a config (new bind host, paths, webhook) that takes effect on restart. Fix: member allowlist + streaming size caps, SQLite integrity check, config schema validation, apply-on-restart like Bookarr.
3. **yt-dlp argument injection surface** — the video URL is appended as a bare final argument with no `--` separator (`backend/app/services/ytdlp.py:1990`), and format/template/subtitle settings flow into argv (`backend/app/services/ytdlp.py:1941-1985`). URLs are normally constructed from YouTube IDs, which limits reachability, but any path that lets a stored/imported URL start with `-` becomes yt-dlp option injection (e.g. `--exec`). Fix: insert `--` before the URL everywhere yt-dlp is invoked, validate stored URLs to http(s) YouTube hosts, and allowlist format-selector characters.
4. **No Host-header guard** — unlike Bookarr/Media Home, nothing rejects unexpected `Host` values; combined with LAN CORS origins (`backend/app/web_security.py:7-14`, credentials off) and `SameSite=Lax` cookie, DNS-rebinding/CSRF resistance rests on the cookie and API key alone. Fix: add the sibling apps' Host guard (loopback + own addresses + configured public host) and require JSON content-type on writes.
5. **Unsigned installer; dependency pins are stale/unbounded** — no signing in `packaging/ytarr.iss`/`scripts/build-exe.ps1`; `backend/requirements.txt` pins old FastAPI/SQLAlchemy/Pillow while `yt-dlp>=2024.8.6` and build-time `pyinstaller>=6.3` are unbounded, and there is no Python lockfile. Impact: SmartScreen click-through, and a compromised/broken upstream release is pulled automatically at build/update time (tool updates are checksum-verified, pip installs are not). Fix: sign releases + publish sums, refresh pins, hash-pin or lock Python deps, keep pip-audit in `scripts/test.ps1` gating releases.

### Minor
1. **Plain HTTP on `0.0.0.0` by default** — documented and warned in System, but login/session/API key cross the LAN (or port-forward) in clear text. Prefer loopback + reverse proxy/VPN; if LAN bind stays default, show the warning on the login page too.
2. **API key in poster URLs** — `?apikey=` on poster/fanart (`backend/app/auth.py:298-303`) leaks into browser history, proxy logs and screenshots. Use short-lived signed image URLs instead.
3. **Settings GET exposes full filesystem paths and config location** — `backend/app/schemas.py:218-282`. Authenticated-only; still, hub/API-key clients do not need paths — split owner-UI settings from API-key settings.
4. **Webhook/Plex SSRF by configuration** — webhook and Plex URLs are owner-set and fetched server-side (`backend/app/services/notify.py:25`, `backend/app/services/plex.py:63-239`) without private-address policy. Low risk while owner-only; validate scheme/host and block metadata addresses, never follow redirects with the Plex token.
5. **`nocheck_certificates` toggle** — `backend/app/config.py:104-106`, `backend/app/services/ytdlp.py:473-474,731-734`. Necessary escape hatch, but it should auto-expire / warn persistently in System while on, since it disables TLS verification for downloads and cookies.
6. **Giant modules** — `backend/app/api/__init__.py` (~2000 lines), `frontend/src/pages/SettingsPage.tsx` and `ChannelDetailPage.tsx` (60-74 KB), `backend/app/services/monitor.py`/`ytdlp.py` (52-75 KB). Not a vulnerability, but auth/path checks are easy to miss in review; split by resource and keep the security tests mapped to routes.

### UI review (code-only; not visually rendered)
Grade: **B**. Mature Sonarr-style layout, multiple themes (`frontend/src/index.css:3-55`, `frontend/src/theme.ts`), toasts, labelled forms, loading/empty states, reduced-motion support. Top fixes: (1) Settings is a 60 KB single page — add search + section anchors and mark changed/restart-required fields inline (restart-required state exists server-side); (2) modal backdrops are click-only divs (`frontend/src/components/ChannelAddModal.tsx:402`, `FolderPicker.tsx:52`, `PosterPicker.tsx:68`, ChannelDetail modals) — add Escape-to-close, focus trap and return-focus for keyboard users; (3) long channel/video lists need virtualization or "show more" (already suggested in Pending work) before 1000-episode channels jank; (4) `--text-muted:#8b9faf` at small sizes and the red theme's `--success-text:#2ba640` on `#0f0f0f` (`frontend/src/index.css:12,50`) are contrast-borderline — verify with a checker per theme; (5) destructive actions (delete source/files, clear failed, restore backup) should state exactly what files will be removed, in-app, not only in tooltips.

### Keep or abandon?
**Verdict: keep.** Tube Archivist (full YouTube media server + search, multi-container), Pinchflat (simple channel watcher; maintenance-only since late 2025 per current comparisons), ytdl-sub (YAML/cron), TubeSync and Youtarr (deep Plex playlist sync) are all real alternatives, and Youtarr is the closest feature rival. None matches ytarr's specific combination: native Windows tray/installer (no Docker), Sonarr-style seasons/episode numbering with `[youtubeId]` filenames, music mode, Plex metadata push + watched sync, Arrs Hub API-key integration, and pairing with Media Home. Migration would mean re-mapping every source, season rule and watched state for no clear gain. Keep it, fix the Critical above first, and borrow ideas (Youtarr playlist sync, Pinchflat filters) instead of switching.

## Note from Andrew (2026-12-30)

Portable exe builds are not needed for this project. Do not spend time building, maintaining, or fixing portable exe packaging; if a portable build exists, it can be removed/ignored. (For Market-Advisor-v1 this also means the portable zip that exported plaintext tokens should simply go away rather than be hardened.)

## 2026-12-31 safe-fix pass

Branch `fix/2026-12-31-safe-pass` (from `master`, plus the docs note that was only on `main`; that note was also copied to `master` separately in 76460b5).

1. API key on unauthenticated pages — PARTLY FIXED (narrowed; see Follow-up and Still open below): with Forms login off, the page only includes the API key when the browser is on the ytarr PC itself (loopback connection with no proxy/forwarding headers). Other devices on the LAN or outside get no key. With Forms login on, the key is still only included for a logged-in session. Tests added.
2. Backup restore limits — DONE: restore now rejects unexpected entries, folders, `..`, absolute paths and drive letters (zip-slip), more than 50 entries, oversized files (config 5 MB, database 2 GB), encrypted entries, a config that is not a YAML mapping, and a database that is not a valid SQLite file. Everything is checked and staged before any live file is replaced. A rejected backup returns HTTP 400. Tests added.
3. yt-dlp argument injection — DONE: `--` is placed before the URL in every yt-dlp call, and the URL must be http(s) on a YouTube host (or a `ytsearch` query) and must not start with `-`. Tests added.
4. Host-header guard — DONE: requests whose Host is a DNS name other than localhost, this PC's own name, or a host from `cors_allowed_origins` are refused with HTTP 400. Any IP address is allowed, so LAN and remote access by IP keeps working. If you reach ytarr by a DNS name (for example a Tailscale `*.ts.net` name or a DDNS name), add `https://that-name` to `cors_allowed_origins` in Settings and restart.
5. README — DONE: page table updated to the current pages, and the note saying there is no backfill option corrected.

Also: the note from Andrew on branch `main` (portable exe builds not needed) was folded into this branch.

Checks: backend tests 82 passed, 1 skipped; frontend build OK.

### Follow-up (2026-12-31, branch `fix/2026-12-31-followup`)

- Proxied requests — DONE: with login off, a request that carries any `X-Forwarded-*`, `Forwarded`, `X-Real-IP`, `Via`, or similar proxy header never gets the API key embedded, even if it arrives from loopback or the header is empty. The first pass already checked the main headers; this tightens it to any presence of such a header and adds tests for each header over IPv4 and IPv6 loopback.
- Bind and rotation docs — DONE: default bind stays `0.0.0.0:8199` because Andrew reaches ytarr from other devices. README and this file explain how to switch to `127.0.0.1` and add a "Rotate API key" note. ytarr already has a key control: Settings → Security — Authentication → API key → **Regenerate**, so no new control was added.

**Limit ytarr to this PC (optional):** set Settings → Bind address to `127.0.0.1` and save, or quit ytarr and set `host: 127.0.0.1` in `config.yaml`, then fully quit and restart. Leave the default `0.0.0.0` unchanged unless Andrew asks.

**Rotate API key:** if the instance was ever reachable with login off before this fix, regenerate the key in Settings → Security — Authentication → API key → **Regenerate**, then update everything that uses it (Arrs Hub, Arrs Hub Mobile, Media Home, and any scripts). Do not rotate Andrew's key automatically; this is his decision.

### Still open

1. **Default bind:** ytarr still listens on `0.0.0.0:8199` over plain HTTP by default, intentionally. Anyone who needs local-only access must change it manually.
2. **Reverse proxy on the same PC:** a proxy or tunnel that forwards to localhost **without** adding forwarding headers (some nginx, Caddy or TCP-tunnel setups) still looks like a local browser, and with login off it would receive the API key. Use Forms login whenever a proxy or tunnel is in front of ytarr.
3. **Key rotation:** these changes do not invalidate an API key that was already exposed. Andrew still needs to decide whether to regenerate it and update connected apps.
4. **Not installed yet:** no version bump or release was made for these fixes; they reach the live PC only with the next build and install.
5. **Other Dec 30 audit findings remain open:** secrets in plaintext `config.yaml` and backups (Important 1); the API key returned by login; unsigned installer and stale dependency pins (Important 5); API key in poster/fanart URLs; full paths in Settings GET; webhook/Plex URL validation; the certificate-check toggle; large modules. Backup restore still applies while the app is running and requires a restart afterwards.
6. **Host guard:** Host names other than IP addresses, localhost and this PC's name must be listed in `cors_allowed_origins`.

## Repo layout

`master` is the default branch and the single source of truth. Do fixes on a short-lived branch, open a pull request into `master`, and delete the branch once merged.

## 2026-12-31 branch cleanup addendum

- Removed from GitHub on 2026-12-31: `fix/2026-12-31-followup`, `fix/2026-12-31-safe-pass` and `main`.
- `master` is the default branch and is now the single source of truth.

## Still open — addendum (juno, 2026-12-31)

- STILL NEEDS WORK — `api_auth_required: false` means a fully open API (no key required at all); this setting was not listed in Still open above. Leave it off only on a trusted LAN; prefer Forms login + API key.
- STILL NEEDS WORK — JSON content-type check on write routes was not listed above; verify mutating routes reject non-JSON/simple requests (CSRF-adjacent) and add tests.

## 2027-01-01 Audit status (complete)

Checked against the current code on the default branch (static reading; no new build or on-device test). This section supersedes earlier status lists where they differ; earlier sections are kept as history. An item that is only partly fixed is marked **STILL OPEN**.

### Audit findings (2026-12-30)
- **Critical 1 — API key embedded for unauthenticated visitors — STILL OPEN (partly fixed in PR #2 and PR #3):** with Forms login off, only a direct loopback browser without proxy headers gets the key, and other devices get no key; a same-PC proxy or tunnel that adds no forwarding headers still looks local. Rotate any key that was exposed before this fix.
- **Important 1 — Secrets in plaintext config, browser and backups — STILL OPEN:** `config.yaml` is saved without restricting permissions, the settings API returns secrets, login returns the API key for browser `localStorage`, and backups contain the whole config unencrypted.
- **Important 2 — Backup restore unbounded and unvalidated — STILL OPEN (partly fixed in PR #2):** restores now enforce an entry allowlist, size limits and a SQLite integrity check; the config is only checked to be a YAML mapping, with no full schema or version check, and the restore still replaces files while the app is running.
- **Important 3 — yt-dlp argument injection — FIXED (PR #2):** yt-dlp calls place `--` before the URL, and URLs must be HTTP(S) YouTube links or `ytsearch` queries that do not start with `-`.
- **Important 4 — No Host-header guard — FIXED (PR #2):** unexpected DNS names in the Host header are refused; IP addresses, localhost, this PC's name and hosts from `cors_allowed_origins` are allowed. Optional extra hardening: require JSON content types on writes.
- **Important 5 — Unsigned installer and stale/unbounded dependency pins — STILL OPEN:** the installer is still unsigned, the same old Python pins remain, `yt-dlp` and PyInstaller have no upper bound, and there is no Python lockfile; pip-audit does run in `scripts/test.ps1`.
- **Minor 1 — Plain HTTP on all interfaces by default — STILL OPEN:** the default remains plain HTTP on every interface so other devices can connect; the login page shows no cleartext warning. Prefer Forms login with a VPN or HTTPS proxy, or bind to `127.0.0.1` for local-only use.
- **Minor 2 — API key in poster URLs — STILL OPEN:** poster and fanart requests can still carry `?apikey=`; replace with short-lived signed image URLs.
- **Minor 3 — Settings GET exposes full filesystem paths — STILL OPEN:** the same authenticated settings response still returns full paths and the config location to every client; split owner-UI settings from API-key settings.
- **Minor 4 — Webhook/Plex URL validation — STILL OPEN:** webhook and Plex requests still use the configured URLs without blocking metadata addresses or disabling redirects that could carry the Plex token.
- **Minor 5 — `nocheck_certificates` toggle — STILL OPEN:** it is off by default, but once enabled it does not expire and the System page does not show a persistent warning.
- **Minor 6 — Giant modules — STILL OPEN:** `backend/app/api/__init__.py`, the large frontend pages, and `monitor.py`/`ytdlp.py` remain large; split by resource.

### UI review (2026-12-30)
- **UI 1 — Settings navigation — STILL OPEN:** add Settings search and section anchors, and mark changed and restart-required fields inline.
- **UI 2 — Modal keyboard support — STILL OPEN:** FolderPicker and PosterPicker already close on Escape, but ChannelAddModal does not, and the modals still lack consistent focus trapping and focus return.
- **UI 3 — Long lists — STILL OPEN:** add virtualization or "show more" for long channel and video lists.
- **UI 4 — Contrast — STILL OPEN:** `--text-muted: #8b9faf` and the red theme's `--success-text: #2ba640` are unchanged; check contrast in each theme.
- **UI 5 — Destructive action confirmations — STILL OPEN:** destructive actions still use generic confirmation dialogs; show in-app exactly which files will be removed.

### Optional API authentication setting
- `api_auth_required` defaults to **true** in both `backend/app/config.py` and `config.example.yaml`, and the default login method is Forms, so the default install does require authentication. The installed copy's local settings were not checked.
- STILL OPEN (configuration caution) — An owner can still turn off both Forms login and `api_auth_required`, which leaves the API reachable without any credentials. Keep Forms login and API authentication on, or bind ytarr to `127.0.0.1` if authentication is turned off.

### Other follow-ups
- STILL OPEN — Key rotation is still Andrew's decision if the API key was ever exposed while login was off (Settings → Security → Authentication → API key → Regenerate).
- STILL OPEN — Build and install a new version before these fixes take effect on the PC.
