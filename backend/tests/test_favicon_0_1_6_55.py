"""Themed favicons are served as images instead of the SPA page (0.1.6.55)."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import main as appmain  # noqa: E402

FRONTEND = ROOT.parent / "frontend"


class FaviconTests(unittest.TestCase):
    def test_every_theme_has_a_served_icon(self) -> None:
        theme_src = (FRONTEND / "src" / "theme.ts").read_text(encoding="utf-8")
        themes = re.findall(r'\{ id: "([a-z-]+)"', theme_src)
        self.assertIn("dark-teal", themes)
        client = TestClient(appmain.app, base_url="http://localhost")
        with patch.object(appmain, "FRONTEND_DIST", FRONTEND / "public"):
            for theme in themes:
                resp = client.get(f"/favicon-{theme}.png")
                self.assertEqual(resp.status_code, 200, theme)
                self.assertEqual(resp.headers["content-type"], "image/png")
                self.assertTrue(resp.content.startswith(b"\x89PNG"))
            self.assertEqual(client.get("/favicon.ico").headers["content-type"], "image/x-icon")
            self.assertEqual(client.get("/favicon.svg").headers["content-type"], "image/svg+xml")


if __name__ == "__main__":
    unittest.main()
