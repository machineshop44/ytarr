"""Short-video skip policy for 0.1.6.53."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import short_skip  # noqa: E402


def _cfg(**extra):
    data = dict(skip_short_videos=True, min_video_duration_seconds=120)
    data.update(extra)
    return SimpleNamespace(**data)


class ShortSkipTests(unittest.TestCase):
    def test_default_skips_under_120(self) -> None:
        cfg = _cfg()
        self.assertTrue(short_skip.is_short_video(119, cfg=cfg))
        self.assertFalse(short_skip.is_short_video(120, cfg=cfg))
        self.assertFalse(short_skip.is_short_video(121, cfg=cfg))

    def test_unknown_duration_is_not_short(self) -> None:
        self.assertFalse(short_skip.is_short_video(None, cfg=_cfg()))
        self.assertFalse(short_skip.is_short_video(0, cfg=_cfg()))

    def test_music_is_never_skipped(self) -> None:
        self.assertFalse(short_skip.is_short_video(30, media_type="audio", cfg=_cfg()))

    def test_setting_off_keeps_shorts(self) -> None:
        self.assertFalse(short_skip.is_short_video(30, cfg=_cfg(skip_short_videos=False)))

    def test_reason_names_the_limit(self) -> None:
        text = short_skip.skip_reason(45, _cfg())
        self.assertIn("120", text)
        self.assertIn("45", text)


if __name__ == "__main__":
    unittest.main()
