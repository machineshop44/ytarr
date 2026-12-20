"""Security regression tests for 0.1.6.50.

No real credential appears here: weak defaults are matched by SHA-256 only, and
login tests use randomly generated values.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))

from app import config as cfgmod  # noqa: E402
from app import auth  # noqa: E402
from app.services import path_policy, youtube_cookies  # noqa: E402

# sha256 of strings that must never come back as defaults in the tree
_DENY_SHA256 = {
    "3be9b6f5874c5f67d5c2f38ed828d9770e45111d1579348655211bf56a9d1300",
}


class PathPolicyTests(unittest.TestCase):
    def test_sibling_prefix_is_not_inside(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "library"
            evil = Path(tmp) / "library-evil"
            root.mkdir()
            evil.mkdir()
            (evil / "x.jpg").write_text("x")
            (root / "ok.jpg").write_text("x")
            self.assertTrue(path_policy.is_within(root / "ok.jpg", root))
            self.assertFalse(path_policy.is_within(evil / "x.jpg", root))
            self.assertFalse(path_policy.is_within(root / ".." / "library-evil" / "x.jpg", root))

    def test_ytdlp_path_rules(self) -> None:
        v = path_policy.validate_ytdlp_path
        self.assertEqual(v("", ""), "")
        self.assertEqual(v("yt-dlp", ""), "yt-dlp")
        self.assertEqual(v("yt_dlp", ""), "yt_dlp")
        with self.assertRaises(ValueError):
            v(r"C:\Windows\System32\cmd.exe", "")
        with self.assertRaises(ValueError):
            v("powershell.exe", "")
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "yt-dlp.exe"
            good.write_text("x")
            self.assertEqual(v(str(good), ""), str(good))
            with self.assertRaises(ValueError):
                v(str(Path(tmp) / "yt-dlp.exe.missing" / "yt-dlp.exe"), "")

    def test_ytdlp_saved_value_is_grandfathered(self) -> None:
        legacy = r"D:\odd\custom-name.exe"
        self.assertEqual(path_policy.validate_ytdlp_path(legacy, legacy), legacy)

    def test_ffmpeg_path_rules(self) -> None:
        v = path_policy.validate_ffmpeg_path
        self.assertEqual(v("", ""), "")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            exe = d / ("ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg")
            exe.write_text("x")
            self.assertEqual(v(str(exe), ""), str(exe))
            self.assertEqual(v(str(d), ""), str(d))
            other = d / "notepad.exe"
            other.write_text("x")
            with self.assertRaises(ValueError):
                v(str(other), "")

    def test_cookies_path_rules(self) -> None:
        v = path_policy.validate_cookies_path
        self.assertEqual(v("", ""), "")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(v(str(Path(tmp) / "c.txt"), ""), str(Path(tmp) / "c.txt"))
            with self.assertRaises(ValueError):
                v(str(Path(tmp) / "boot.ini"), "")
            with self.assertRaises(ValueError):
                v(tmp, "")


class RealConfigStillValid(unittest.TestCase):
    """Loads the owner's installed config (if present) and checks upgrade safety."""

    def _real_config_path(self) -> Path | None:
        env = os.environ.get("YTARR_REAL_CONFIG")
        cands = [Path(env)] if env else []
        local = os.environ.get("LOCALAPPDATA")
        if local:
            cands.append(Path(local) / "Programs" / "ytarr" / "config.yaml")
        for c in cands:
            if c.is_file():
                return c
        return None

    def test_real_values_pass_validation_and_login_untouched(self) -> None:
        path = self._real_config_path()
        if path is None:
            self.skipTest("no installed ytarr config.yaml on this machine")
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key, fn in (
            ("ytdlp_path", path_policy.validate_ytdlp_path),
            ("ffmpeg_path", path_policy.validate_ffmpeg_path),
        ):
            val = str(data.get(key) or "")
            self.assertEqual(fn(val, val), val, f"{key} must be accepted when unchanged")
            self.assertEqual(fn(val, ""), val, f"{key} must also pass the rules on its own")
        cookies = str(data.get("ytdlp_cookies_path") or "")
        self.assertEqual(path_policy.validate_cookies_path(cookies, cookies), cookies)

        before = str(data.get("password_hash") or "")
        if not before:
            self.skipTest("installed config has no password_hash")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfgmod.AppConfig(**data)
            cfg.data_dir = tmp
            old = cfgmod._runtime_config
            try:
                cfgmod._runtime_config = cfg
                with patch.object(cfgmod, "config_file_path", return_value=Path(tmp) / "c.yaml"):
                    out = cfgmod.ensure_auth_credentials(cfg)
            finally:
                cfgmod._runtime_config = old
            self.assertEqual(out.password_hash, before, "existing login hash must not change")
            self.assertEqual(out.username, str(data.get("username") or ""))
            self.assertFalse(out.password_change_required)
            self.assertFalse((Path(tmp) / cfgmod.FIRST_RUN_PASSWORD_FILE).exists())


class FirstRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old = cfgmod._runtime_config
        self._p = patch.object(cfgmod, "config_file_path", return_value=self.tmp / "config.yaml")
        self._p.start()

    def tearDown(self) -> None:
        self._p.stop()
        cfgmod._runtime_config = self._old
        try:
            self._tmp.cleanup()
        except PermissionError:
            pass

    def test_fresh_install_gets_random_one_time_password(self) -> None:
        cfg = cfgmod.AppConfig(data_dir=str(self.tmp), api_key="k" * 32)
        cfgmod._runtime_config = cfg
        out = cfgmod.ensure_auth_credentials(cfg)
        self.assertEqual(out.username, "admin")
        self.assertTrue(out.password_change_required)
        f = self.tmp / cfgmod.FIRST_RUN_PASSWORD_FILE
        self.assertTrue(f.is_file())
        text = f.read_text(encoding="utf-8")
        m = re.search(r"^password: (\S+)$", text, re.M)
        self.assertIsNotNone(m)
        self.assertTrue(auth.verify_password(m.group(1), out.password_hash))  # type: ignore[union-attr]
        self.assertNotIn("password", yaml.safe_dump(out.model_dump()).replace("password_hash", "").replace("password_change_required", ""))
        # idempotent: second call must not regenerate
        h = out.password_hash
        again = cfgmod.ensure_auth_credentials(out)
        self.assertEqual(again.password_hash, h)

    def test_two_fresh_installs_differ(self) -> None:
        a = cfgmod.AppConfig(data_dir=str(self.tmp), api_key="a" * 32)
        cfgmod._runtime_config = a
        ha = cfgmod.ensure_auth_credentials(a).password_hash
        b = cfgmod.AppConfig(data_dir=str(self.tmp), api_key="b" * 32)
        cfgmod._runtime_config = b
        hb = cfgmod.ensure_auth_credentials(b).password_hash
        self.assertNotEqual(ha, hb)

    def test_existing_install_is_left_alone(self) -> None:
        pw = secrets.token_urlsafe(12)
        h = auth.hash_password(pw)
        cfg = cfgmod.AppConfig(
            data_dir=str(self.tmp), api_key="c" * 32, username="someone", password_hash=h
        )
        cfgmod._runtime_config = cfg
        out = cfgmod.ensure_auth_credentials(cfg)
        self.assertEqual(out.password_hash, h)
        self.assertEqual(out.username, "someone")
        self.assertFalse(out.password_change_required)
        self.assertFalse((self.tmp / cfgmod.FIRST_RUN_PASSWORD_FILE).exists())


class CookieUploadTests(unittest.TestCase):
    GOOD = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc123\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t2000000000\t__Secure-1PSID\tdef456\n"
    )

    def test_valid_file_passes(self) -> None:
        out = youtube_cookies.validate_netscape(self.GOOD)
        self.assertIn("SID", out)

    def test_wrong_format_rejected_without_echoing_content(self) -> None:
        secret = "tok_" + secrets.token_hex(8)
        with self.assertRaises(ValueError) as cm:
            youtube_cookies.validate_netscape(f"hello world {secret}\n")
        self.assertNotIn(secret, str(cm.exception))

    def test_no_youtube_cookies_rejected(self) -> None:
        with self.assertRaises(ValueError):
            youtube_cookies.validate_netscape(".example.com\tTRUE\t/\tTRUE\t2000000000\tA\tB\n")

    def test_binary_and_oversize_rejected(self) -> None:
        with self.assertRaises(ValueError):
            youtube_cookies.validate_netscape("\x00\x01" + self.GOOD)
        with self.assertRaises(ValueError):
            youtube_cookies.validate_netscape(self.GOOD + "#" + "x" * (youtube_cookies.MAX_COOKIE_BYTES + 10))

    def test_status_never_returns_contents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "youtube-cookies.txt"
            f.write_text(self.GOOD, encoding="utf-8")
            cfg = cfgmod.AppConfig(data_dir=tmp, ytdlp_cookies_path=str(f))
            with patch.object(youtube_cookies, "get_config", return_value=cfg):
                st = youtube_cookies.status()
            self.assertNotIn("abc123", repr(st))
            self.assertTrue(st["signed_in"])


class NoWeakDefaultsInTree(unittest.TestCase):
    """Fails if a known-weak default string reappears anywhere in shipped source."""

    _SKIP_DIRS = {"node_modules", "dist", "build", "release", ".git", "__pycache__", "tests"}
    _EXTS = {".py", ".ts", ".tsx", ".md", ".yaml", ".yml", ".json", ".ps1", ".iss", ".bat", ".html"}

    def test_no_denylisted_token(self) -> None:
        hits: list[str] = []
        token = re.compile(r"[A-Za-z0-9_@!#$%^&*.\-]{6,64}")
        for base in (ROOT / "app", REPO / "frontend" / "src", REPO / "scripts", REPO / "packaging"):
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in self._EXTS:
                    continue
                if any(part in self._SKIP_DIRS for part in p.parts):
                    continue
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for tok in token.findall(text):
                    if hashlib.sha256(tok.encode()).hexdigest() in _DENY_SHA256:
                        hits.append(str(p.relative_to(REPO)))
                        break
        for name in ("README.md", "config.example.yaml"):
            p = REPO / name
            if p.is_file():
                for tok in token.findall(p.read_text(encoding="utf-8", errors="ignore")):
                    if hashlib.sha256(tok.encode()).hexdigest() in _DENY_SHA256:
                        hits.append(name)
                        break
        self.assertEqual(hits, [], f"weak default string found in: {hits}")

    def test_hash_password_never_called_with_a_literal(self) -> None:
        pat = re.compile(r"hash_password\(\s*[\"']")
        bad = [
            str(p.relative_to(REPO))
            for p in (ROOT / "app").rglob("*.py")
            if pat.search(p.read_text(encoding="utf-8", errors="ignore"))
        ]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
