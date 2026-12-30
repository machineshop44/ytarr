"""Activity indicator, custom posters, folder browsing and title rules (0.1.6.54)."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import api as api_mod  # noqa: E402
from app.db import Base, get_db  # noqa: E402
from app.models import DownloadJob, MonitoredSource, Video, VideoStatus  # noqa: E402
from app.services import activity, folders, images, monitor, short_skip, title_rules, ytdlp  # noqa: E402


def _png(size=(320, 180)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 40, 40)).save(out, "PNG")
    return out.getvalue()


class TitleRuleTests(unittest.TestCase):
    def test_parse_and_normalize(self) -> None:
        self.assertEqual(title_rules.normalize(" Trailer, trailer\nLive   stream ,, "), "Trailer, Live stream")

    def test_whole_words_only(self) -> None:
        self.assertIsNone(title_rules.reject_reason("Trailers everywhere", ["trailer"], []))
        self.assertIn("trailer", title_rules.reject_reason("Official TRAILER!", ["trailer"], []))
        self.assertIsNotNone(title_rules.reject_reason("Fun #shorts", ["#shorts"], []))
        self.assertIsNotNone(title_rules.reject_reason("Café tour", ["cafe"], []))
        self.assertIsNone(title_rules.reject_reason("abc", [".*"], []))

    def test_require(self) -> None:
        self.assertIsNone(title_rules.reject_reason("Full episode 3", [], ["episode"]))
        self.assertIn("none of", title_rules.reject_reason("Clip", [], ["episode"]))


class ImageUrlTests(unittest.TestCase):
    def test_video_thumbnails_are_left_alone(self) -> None:
        url = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
        self.assertEqual(ytdlp._normalize_yt_image_url(url), url)
        self.assertTrue(ytdlp._normalize_yt_image_url("https://yt3.googleusercontent.com/abc").endswith("-rj"))


class FolderTests(unittest.TestCase):
    def test_lists_only_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "b").mkdir()
            (base / "A").mkdir()
            (base / ".hidden").mkdir()
            (base / "file.txt").write_text("x")
            out = folders.browse(tmp)
            self.assertEqual([f["name"] for f in out["folders"]], ["A", "b"])
            self.assertEqual(out["parent"], str(base.parent))

    def test_drives_and_rejections(self) -> None:
        self.assertTrue(folders.browse("")["folders"])
        with self.assertRaises(ValueError):
            folders.browse("relative/path")
        if os.name == "nt":
            for bad in (r"\\server\share", "//server/share", r"\/server\share", r"\\?\C:\Windows"):
                with self.assertRaises(ValueError):
                    folders.browse(bad)


class ActivityTests(unittest.TestCase):
    def test_nested_work_is_one_task(self) -> None:
        with activity.track("outer") as task:
            with activity.track("inner"):
                task.update("x", 1, 2)
                rows = activity.running()
                self.assertEqual([r["label"] for r in rows], ["outer"])
                self.assertEqual(rows[0]["done"], 1)
        self.assertEqual(activity.running(), [])


class DbCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.cfg = SimpleNamespace(
            library_root=str(base / "lib"),
            music_library_root=str(base / "music"),
            skip_short_videos=False,
            skip_title_keywords="trailer",
            downloads_paused=False,
            authentication_method="none",
            username="",
            password_hash="",
            host="127.0.0.1",
            port=8199,
        )
        self.engine = create_engine(f"sqlite:///{(base / 't.db').as_posix()}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.patches = [
            patch.object(monitor, "get_config", return_value=self.cfg),
            patch.object(short_skip, "get_config", return_value=self.cfg),
            patch.object(api_mod, "get_config", return_value=self.cfg),
            patch.object(monitor, "_log_title_skip"),
            patch("app.services.plex.refresh_show_metadata"),
        ]
        for p in self.patches:
            p.start()
        self.db = self.Session()
        self.source = MonitoredSource(url="https://www.youtube.com/@t", title="T", folder_name="T", monitor_mode="all")
        self.db.add(self.source)
        self.db.commit()
        app = FastAPI()
        app.include_router(api_mod.router)

        def _db():
            s = self.Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = _db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.db.close()
        for p in self.patches:
            p.stop()
        self.engine.dispose()
        self.tmp.cleanup()

    def _check(self, titles, **kw):
        entries = [ytdlp.PlaylistEntry(video_id=f"vid{i:08d}", title=t) for i, t in enumerate(titles)]
        with patch.object(monitor.ytdlp, "list_entries", return_value=entries):
            monitor.check_source(self.db, self.source, initial=True, **kw)
        return {v.title: v for v in self.db.query(Video).all()}

    def test_ingest_applies_rules(self) -> None:
        self.source.require_title_keywords = "episode"
        rows = self._check(["Episode 1", "Episode 2 trailer", "Vlog"])
        self.assertEqual(rows["Episode 1"].status, VideoStatus.WANTED.value)
        self.assertEqual(rows["Episode 2 trailer"].status, VideoStatus.IGNORED.value)
        self.assertIn("trailer", rows["Episode 2 trailer"].error)
        self.assertEqual(rows["Vlog"].status, VideoStatus.IGNORED.value)

    def test_hand_picked_and_music_are_exempt(self) -> None:
        rows = self._check(["Trailer"], wanted_ids={"vid00000000"})
        self.assertEqual(rows["Trailer"].status, VideoStatus.WANTED.value)
        self.source.media_type = "audio"
        self.assertEqual(title_rules.rules_for(self.db, self.source, self.cfg), ([], []))

    def test_nested_playlist_inherits(self) -> None:
        self.source.skip_title_keywords = "teaser"
        child = MonitoredSource(url="https://www.youtube.com/playlist?list=x", title="C", source_type="playlist", parent_source_id=self.source.id)
        self.db.add(child)
        self.db.commit()
        self.assertEqual(title_rules.rules_for(self.db, child, self.cfg)[0], ["trailer", "teaser"])

    def test_custom_poster_survives_refresh(self) -> None:
        sid = self.source.id
        r = self.client.put(f"/api/sources/{sid}/poster", content=_png())
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body["custom_poster"])
        self.assertEqual(body["poster_version"], 1)
        with Image.open(body["poster_path"]) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertGreater(im.height, im.width)
        with patch.object(monitor.ytdlp, "fetch_channel_artwork") as fetch:
            r = self.client.post(f"/api/sources/{sid}/refresh-artwork")
            fetch.assert_not_called()
        self.assertTrue(r.json()["custom_poster"])
        with patch.object(monitor.ytdlp, "fetch_channel_artwork", return_value=(Path(body["poster_path"]), None)):
            r = self.client.delete(f"/api/sources/{sid}/poster")
        self.assertFalse(r.json()["custom_poster"])
        self.assertEqual(r.json()["poster_version"], 2)

    def test_bad_uploads(self) -> None:
        sid = self.source.id
        self.assertEqual(self.client.put(f"/api/sources/{sid}/poster", content=b"<svg/>").status_code, 400)
        with patch.object(images, "MAX_UPLOAD_BYTES", 10):
            self.assertEqual(self.client.put(f"/api/sources/{sid}/poster", content=_png()).status_code, 413)
        r = self.client.post(f"/api/sources/{sid}/poster/choose", json={"video_id": "abcdefghijk"})
        self.assertEqual(r.status_code, 404)
        r = self.client.post(f"/api/sources/{sid}/poster/choose", json={"video_id": "../../etc/x"})
        self.assertEqual(r.status_code, 422)

    def test_activity_endpoint(self) -> None:
        v = Video(source_id=self.source.id, video_id="abcdefghijk", title="Ep", status="downloading")
        self.db.add(v)
        self.db.commit()
        self.db.add(DownloadJob(video_id=v.id, status="downloading", progress=40))
        self.db.commit()
        with activity.track("Checking T"):
            body = self.client.get("/api/activity").json()
        self.assertEqual(body["downloads"][0]["title"], "Ep")
        self.assertEqual(body["tasks"][0]["label"], "Checking T")

    def test_browse_needs_session_with_forms(self) -> None:
        self.assertEqual(self.client.post("/api/settings/browse-folders", json={"path": ""}).status_code, 200)
        self.cfg.authentication_method, self.cfg.username, self.cfg.password_hash = "forms", "u", "h"
        self.assertEqual(self.client.post("/api/settings/browse-folders", json={"path": ""}).status_code, 403)

    def test_hub_addresses(self) -> None:
        with patch.object(api_mod, "get_listen_bind", return_value=("127.0.0.1", 8199)):
            self.assertEqual(self.client.get("/api/settings/hub-addresses").json(), {"local": "http://127.0.0.1:8199", "network": []})


if __name__ == "__main__":
    unittest.main()
