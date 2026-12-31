"""Safe-fix pass tests (2026-12-31): bootstrap API key, backup restore limits, yt-dlp args, Host guard."""
from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import main as appmain  # noqa: E402
from app.services import backup as backup_mod  # noqa: E402
from app.services import ytdlp as ytdlp_mod  # noqa: E402
from app.web_security import host_header_allowed  # noqa: E402


class _FakeClient:
    def __init__(self, host: str) -> None:
        self.host = host


class _FakeRequest:
    """Minimal stand-in so the peer address can be chosen (TestClient cannot set it here)."""

    def __init__(self, host: str, headers: dict | None = None) -> None:
        self.client = _FakeClient(host)
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.cookies: dict = {}


def _bootstrap(html: str) -> dict:
    m = re.search(r"window\.__YTARR__=(.*?);<\/script>", html)
    assert m, "bootstrap missing"
    return json.loads(m.group(1).replace("\\u003c", "<"))


class BootstrapKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        dist = Path(self.tmp.name)
        (dist / "index.html").write_text("<html><head></head><body></body></html>", encoding="utf-8")
        self.p = patch.object(appmain, "FRONTEND_DIST", dist)
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()
        self.tmp.cleanup()

    def _cfg(self, method: str):
        from app.config import get_config

        cfg = get_config().model_copy()
        cfg.authentication_method = method
        cfg.api_key = "unit-test-api-key"
        if method == "forms":
            cfg.username = "someone"
            cfg.password_hash = cfg.password_hash or "x"
        return cfg

    def test_forms_off_remote_visitor_gets_no_key(self) -> None:
        cfg = self._cfg("none")
        with patch.object(appmain, "ensure_auth_credentials", lambda c: cfg), patch.object(appmain, "get_config", lambda: cfg):
            data = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", _FakeRequest("192.168.1.77")))
        self.assertEqual(data["apiKey"], "")

    def test_forms_off_local_browser_still_gets_key(self) -> None:
        cfg = self._cfg("none")
        with patch.object(appmain, "ensure_auth_credentials", lambda c: cfg), patch.object(appmain, "get_config", lambda: cfg):
            data = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", _FakeRequest("127.0.0.1")))
        self.assertEqual(data["apiKey"], "unit-test-api-key")

    def test_forms_off_loopback_through_proxy_gets_no_key(self) -> None:
        cfg = self._cfg("none")
        with patch.object(appmain, "ensure_auth_credentials", lambda c: cfg), patch.object(appmain, "get_config", lambda: cfg):
            data = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", _FakeRequest("127.0.0.1", {"X-Forwarded-For": "203.0.113.9"})))
        self.assertEqual(data["apiKey"], "")

    def test_forms_off_every_proxy_header_withholds_key(self) -> None:
        cfg = self._cfg("none")
        cases = [
            ("X-Forwarded-For", "203.0.113.9"),
            ("X-Forwarded-For", "127.0.0.1"),
            ("X-Forwarded-For", ""),
            ("Forwarded", "for=203.0.113.9;proto=https"),
            ("X-Real-IP", "203.0.113.9"),
            ("X-Forwarded-Proto", "https"),
            ("X-Forwarded-Host", "localhost"),
            ("Via", "1.1 proxy"),
        ]
        with patch.object(appmain, "ensure_auth_credentials", lambda c: cfg), patch.object(appmain, "get_config", lambda: cfg):
            for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                for name, value in cases:
                    with self.subTest(peer=peer, header=name, value=value):
                        req = _FakeRequest(peer, {name: value})
                        self.assertFalse(appmain._request_is_local_browser(req))
                        data = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", req))
                        self.assertEqual(data["apiKey"], "")
                direct = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", _FakeRequest(peer)))
                self.assertEqual(direct["apiKey"], "unit-test-api-key")

    def test_default_bind_stays_reachable_from_other_devices(self) -> None:
        from app.config import AppConfig

        self.assertEqual(AppConfig.model_fields["host"].default, "0.0.0.0")

    def test_forms_on_without_session_gets_no_key(self) -> None:
        cfg = self._cfg("forms")
        with patch.object(appmain, "ensure_auth_credentials", lambda c: cfg), patch.object(appmain, "get_config", lambda: cfg):
            data = _bootstrap(appmain._inject_bootstrap("<html><head></head></html>", _FakeRequest("127.0.0.1")))
        self.assertEqual(data["apiKey"], "")


def _make_zip(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _sqlite_bytes(tmp: Path) -> bytes:
    db = tmp / "src.db"
    conn = sqlite3.connect(db)
    conn.execute("create table t (id integer)")
    conn.commit()
    conn.close()
    return db.read_bytes()


class BackupRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bdir = self.root / "backups"
        self.bdir.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        cfg = type("Cfg", (), {"data_dir": str(self.data)})()
        self.patches = [
            patch.object(backup_mod, "backup_dir", lambda: self.bdir),
            patch.object(backup_mod, "get_config", lambda: cfg),
            patch.object(backup_mod, "config_file_path", lambda: self.root / "config.yaml"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_valid_backup_restores(self) -> None:
        _make_zip(self.bdir / "ok.zip", {"config.yaml": b"port: 8199\n", "ytarr.db": _sqlite_bytes(self.root), "backup.txt": b"x"})
        res = backup_mod.restore_backup("ok.zip")
        self.assertIn("config.yaml", res["restored"])
        self.assertIn("ytarr.db", res["restored"])
        self.assertEqual((self.root / "config.yaml").read_text(), "port: 8199\n")

    def test_zip_slip_and_unexpected_entries_rejected(self) -> None:
        for bad in ("../evil.db", "..\\evil.db", "/abs.db", "sub/ytarr.db", "C:/evil.db", "evil.exe"):
            _make_zip(self.bdir / "bad.zip", {"config.yaml": b"port: 1\n", bad: b"x"})
            with self.assertRaises(ValueError, msg=bad):
                backup_mod.restore_backup("bad.zip")
        self.assertFalse((self.root / "config.yaml").exists())

    def test_too_many_entries_rejected(self) -> None:
        entries = {f"f{i}.db": b"x" for i in range(backup_mod.MAX_BACKUP_ENTRIES + 1)}
        _make_zip(self.bdir / "many.zip", entries)
        with self.assertRaises(ValueError):
            backup_mod.restore_backup("many.zip")

    def test_oversized_config_rejected(self) -> None:
        _make_zip(self.bdir / "big.zip", {"config.yaml": b"a: " + b"x" * (backup_mod.MAX_CONFIG_BYTES + 10)})
        with self.assertRaises(ValueError):
            backup_mod.restore_backup("big.zip")

    def test_non_sqlite_db_rejected_before_replacing(self) -> None:
        (self.data / "ytarr.db").write_bytes(b"original")
        _make_zip(self.bdir / "fake.zip", {"ytarr.db": b"not a database"})
        with self.assertRaises(ValueError):
            backup_mod.restore_backup("fake.zip")
        self.assertEqual((self.data / "ytarr.db").read_bytes(), b"original")

    def test_invalid_config_rejected(self) -> None:
        _make_zip(self.bdir / "cfg.zip", {"config.yaml": b"- just\n- a list\n"})
        with self.assertRaises(ValueError):
            backup_mod.restore_backup("cfg.zip")


class YtdlpArgTests(unittest.TestCase):
    def test_separator_added_before_url(self) -> None:
        out = ytdlp_mod._guard_ytdlp_args(["--dump-json", "https://www.youtube.com/watch?v=dQw4w9wgXcQ"])
        self.assertEqual(out[-2:], ["--", "https://www.youtube.com/watch?v=dQw4w9wgXcQ"])

    def test_option_like_url_rejected(self) -> None:
        for bad in ("--exec=calc", "-o/tmp/x", "--config-location=evil"):
            with self.assertRaises(ytdlp_mod.YtDlpError, msg=bad):
                ytdlp_mod._guard_ytdlp_args(["--dump-json", bad])

    def test_non_youtube_or_non_http_rejected(self) -> None:
        for bad in ("file:///etc/passwd", "https://example.com/watch?v=1", "https://youtube.com.evil.example/x"):
            with self.assertRaises(ytdlp_mod.YtDlpError, msg=bad):
                ytdlp_mod._guard_ytdlp_args([bad])

    def test_search_and_version_allowed(self) -> None:
        self.assertEqual(ytdlp_mod._guard_ytdlp_args(["--version"]), ["--version"])
        self.assertEqual(ytdlp_mod._guard_ytdlp_args(["--dump-json", "ytsearch5:cats"])[-2:], ["--", "ytsearch5:cats"])
        self.assertEqual(ytdlp_mod._guard_ytdlp_args(["https://youtu.be/dQw4w9wgXcQ"])[0], "--")


class HostGuardTests(unittest.TestCase):
    def test_allowed_hosts(self) -> None:
        for h in ("localhost:8199", "127.0.0.1", "192.168.1.20:8199", "[::1]:8199", "10.0.0.5"):
            self.assertTrue(host_header_allowed(h), h)
        self.assertTrue(host_header_allowed("ytarr.example.net", ["https://ytarr.example.net"]))

    def test_rebinding_names_rejected(self) -> None:
        for h in ("evil.example.com", "attacker.test:8199", ""):
            self.assertFalse(host_header_allowed(h), h)

    def test_request_with_bad_host_gets_400(self) -> None:
        client = TestClient(appmain.app, base_url="http://evil.example.com")
        self.assertEqual(client.get("/api/health").status_code, 400)
        ok = TestClient(appmain.app, base_url="http://localhost")
        self.assertNotEqual(ok.get("/api/health").status_code, 400)


if __name__ == "__main__":
    unittest.main()
