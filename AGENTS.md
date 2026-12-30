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
