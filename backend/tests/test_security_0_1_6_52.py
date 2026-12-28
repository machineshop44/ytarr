"""Update-verification tests for 0.1.6.52."""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))

from app.services import ytdlp_update as upd  # noqa: E402


class SumsParseTests(unittest.TestCase):
    def test_parse_sha256sums(self) -> None:
        text = (
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  yt-dlp.exe\n"
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb *yt-dlp\n"
            "not-a-hash file\n"
        )
        parsed = upd.parse_sha256sums(text)
        self.assertEqual(parsed["yt-dlp.exe"], "a" * 64)
        self.assertEqual(parsed["yt-dlp"], "b" * 64)

    def test_ffmpeg_pin_is_dated_and_hashed(self) -> None:
        self.assertTrue(upd.FFMPEG_RELEASE_TAG.startswith("autobuild-"))
        self.assertNotIn("latest", upd._FFMPEG_WIN_ZIP)
        self.assertEqual(len(upd.FFMPEG_SHA256), 64)
        self.assertIn(upd.FFMPEG_ASSET, upd._FFMPEG_WIN_ZIP)
        script = (REPO / "scripts" / "fetch-ffmpeg.ps1").read_text(encoding="utf-8")
        self.assertIn(upd.FFMPEG_RELEASE_TAG, script)
        self.assertIn(upd.FFMPEG_SHA256, script)
        self.assertNotIn("releases/download/latest/", script)


class YtdlpFallbackVerifyTests(unittest.TestCase):
    def test_mismatch_does_not_replace_existing_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "yt-dlp.exe"
            dest.write_bytes(b"old-binary")
            payload = b"new-binary-bytes"

            def fake_download(url, path, *, timeout, max_bytes):
                path.write_bytes(payload)

            sums = hashlib.sha256(b"something-else").hexdigest() + "  yt-dlp.exe\n"
            with patch.object(upd, "_fetch_text", return_value=sums), patch.object(
                upd, "_download_to", side_effect=fake_download
            ), patch.object(upd.sys, "platform", "win32"):
                with self.assertRaises(RuntimeError):
                    upd._download_ytdlp_binary(dest)
            self.assertEqual(dest.read_bytes(), b"old-binary")

    def test_match_installs_and_keeps_previous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "yt-dlp.exe"
            dest.write_bytes(b"old-binary")
            payload = b"verified-binary"
            digest = hashlib.sha256(payload).hexdigest()

            def fake_download(url, path, *, timeout, max_bytes):
                path.write_bytes(payload)

            sums = f"{digest}  yt-dlp.exe\n"
            with patch.object(upd, "_fetch_text", return_value=sums), patch.object(
                upd, "_download_to", side_effect=fake_download
            ), patch.object(upd.sys, "platform", "win32"):
                upd._download_ytdlp_binary(dest)
            self.assertEqual(dest.read_bytes(), payload)
            self.assertEqual(upd.ytdlp_backup_path(dest).read_bytes(), b"old-binary")

    def test_missing_sums_entry_aborts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "yt-dlp.exe"
            dest.write_bytes(b"old-binary")
            with patch.object(upd, "_fetch_text", return_value=""), patch.object(
                upd.sys, "platform", "win32"
            ):
                with self.assertRaises(RuntimeError):
                    upd._download_ytdlp_binary(dest)
            self.assertEqual(dest.read_bytes(), b"old-binary")


class FfmpegVerifyTests(unittest.TestCase):
    def test_bad_ffmpeg_hash_never_extracts_or_replaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ffmpeg"
            dest.mkdir()
            (dest / "ffmpeg.exe").write_bytes(b"old-ffmpeg")

            def fake_download(url, path, *, timeout, max_bytes):
                path.write_bytes(b"not-the-pinned-zip")

            with patch.object(upd, "_download_to", side_effect=fake_download), patch.object(
                upd.sys, "platform", "win32"
            ), patch.object(upd, "ffmpeg_backup_dir", return_value=Path(tmp) / "ffmpeg.prev"):
                with self.assertRaises(RuntimeError):
                    upd._download_ffmpeg(dest)
            self.assertEqual((dest / "ffmpeg.exe").read_bytes(), b"old-ffmpeg")

    def test_zip_slip_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            extract = Path(tmp) / "extract"
            extract.mkdir()
            with zipfile.ZipFile(zpath) as zf:
                with self.assertRaises(RuntimeError):
                    upd._safe_extract_zip(zf, extract)
            self.assertFalse((Path(tmp) / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
