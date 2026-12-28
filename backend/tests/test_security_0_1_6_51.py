"""Security regression tests for 0.1.6.51 (sessions, lockout, proxies, CORS, headers, ?apikey=)."""
from __future__ import annotations

import re
import secrets
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app import web_security as ws  # noqa: E402


def _cfg(tmp: str, **extra):
    base = dict(
        data_dir=tmp,
        api_key=secrets.token_urlsafe(24),
        authentication_method="forms",
        api_auth_required=True,
        trusted_proxies=["127.0.0.1", "::1"],
        cors_allowed_origins=[],
        username="u",
        password_hash="",
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _req(peer: str, xff: str = "", path: str = "/api/x", method: str = "GET", query: str = ""):
    headers = [(b"host", b"t")]
    if xff:
        headers.append((b"x-forwarded-for", xff.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode(),
        "headers": headers,
        "client": (peer, 1234),
        "scheme": "http",
        "server": ("t", 80),
    }
    return Request(scope)


class SessionSecretTests(unittest.TestCase):
    def test_secret_is_random_persisted_and_not_api_key_derived(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            auth._SECRET_CACHE.clear()
            with patch.object(auth, "get_config", return_value=cfg):
                s1 = auth._session_secret()
                self.assertTrue((Path(tmp) / "session.secret").is_file())
                auth._SECRET_CACHE.clear()
                s2 = auth._session_secret()  # re-read from disk
                self.assertEqual(s1, s2)
                self.assertGreaterEqual(len(s1), 32)
                import hashlib

                legacy = hashlib.sha256(cfg.api_key.encode() + b"|ytarr-session").digest()
                self.assertNotEqual(s1, legacy)
                cfg.api_key = secrets.token_urlsafe(24)  # rotating key must not touch the secret
                self.assertEqual(auth._session_secret(), s1)
            auth._SECRET_CACHE.clear()

    def test_two_installs_get_different_secrets(self) -> None:
        secrets_seen = set()
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                auth._SECRET_CACHE.clear()
                with patch.object(auth, "get_config", return_value=_cfg(tmp)):
                    secrets_seen.add(auth._session_secret())
        auth._SECRET_CACHE.clear()
        self.assertEqual(len(secrets_seen), 2)


class ClientIpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = _cfg("x")

    def test_untrusted_peer_cannot_forge_header(self) -> None:
        r = _req("203.0.113.9", xff="1.2.3.4")
        self.assertEqual(auth.client_ip(r, self.cfg), "203.0.113.9")

    def test_trusted_proxy_header_is_honored(self) -> None:
        r = _req("127.0.0.1", xff="198.51.100.7")
        self.assertEqual(auth.client_ip(r, self.cfg), "198.51.100.7")

    def test_spoofed_left_hop_is_skipped(self) -> None:
        # attacker sends "1.1.1.1"; proxy appends the real peer.
        r = _req("127.0.0.1", xff="1.1.1.1, 198.51.100.7")
        self.assertEqual(auth.client_ip(r, self.cfg), "198.51.100.7")

    def test_garbage_header_falls_back_to_peer(self) -> None:
        r = _req("127.0.0.1", xff="not-an-ip")
        self.assertEqual(auth.client_ip(r, self.cfg), "127.0.0.1")

    def test_no_header_uses_peer(self) -> None:
        self.assertEqual(auth.client_ip(_req("127.0.0.1"), self.cfg), "127.0.0.1")


class LockoutTests(unittest.TestCase):
    def test_backoff_persists_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            with patch.object(auth, "get_config", return_value=cfg):
                key = auth.login_key("198.51.100.7", "Admin")
                self.assertEqual(key, auth.login_key("198.51.100.7", " admin "))
                for _ in range(auth._FREE_FAILS - 1):
                    auth.record_login_failure(key)
                self.assertEqual(auth.login_retry_after(key), 0)
                auth.record_login_failure(key)  # 5th failure -> locked
                first = auth.login_retry_after(key)
                self.assertGreater(first, 0)
                self.assertLessEqual(first, int(auth._BASE_LOCK_SEC) + 1)
                auth.record_login_failure(key)  # 6th -> longer
                self.assertGreater(auth.login_retry_after(key), first)
                # "restart": nothing in memory, state comes from disk
                auth._MEM_FAILS.clear()
                self.assertTrue(auth.login_is_locked(key))
                # different username or IP is a separate bucket
                self.assertFalse(auth.login_is_locked(auth.login_key("198.51.100.7", "other")))
                self.assertFalse(auth.login_is_locked(auth.login_key("198.51.100.8", "admin")))
                auth.record_login_success(key)
                self.assertFalse(auth.login_is_locked(key))

    def test_old_failures_are_forgotten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(auth, "get_config", return_value=_cfg(tmp)):
                key = auth.login_key("198.51.100.7", "a")
                auth._store_failure(key, 40, time.time() - auth._FORGET_AFTER_SEC - 10, 0.0)
                auth.record_login_failure(key)
                self.assertFalse(auth.login_is_locked(key))

    def test_lock_is_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(auth, "get_config", return_value=_cfg(tmp)):
                key = auth.login_key("198.51.100.7", "a")
                for _ in range(60):
                    auth.record_login_failure(key)
                self.assertLessEqual(auth.login_retry_after(key), int(auth._MAX_LOCK_SEC) + 1)


class QueryApiKeyTests(unittest.TestCase):
    def test_query_key_only_on_image_routes(self) -> None:
        q = "apikey=abc"
        ok = _req("1.1.1.1", path="/api/sources/12/poster", query=q)
        self.assertEqual(auth._extract_api_key(ok), "abc")
        self.assertEqual(
            auth._extract_api_key(_req("1.1.1.1", path="/api/sources/3/fanart", query="apiKey=zz")), "zz"
        )
        for path in ("/api/sources", "/api/settings", "/api/sources/12/check", "/api/videos/1/file",
                     "/api/sources/12/poster/../../settings"):
            self.assertEqual(auth._extract_api_key(_req("1.1.1.1", path=path, query=q)), "", path)

    def test_query_key_not_for_writes(self) -> None:
        r = _req("1.1.1.1", path="/api/sources/12/poster", method="POST", query="apikey=abc")
        self.assertEqual(auth._extract_api_key(r), "")

    def test_header_works_everywhere(self) -> None:
        scope = {
            "type": "http", "method": "GET", "path": "/api/settings", "query_string": b"",
            "headers": [(b"x-api-key", b"hdr")], "client": ("1.1.1.1", 1), "scheme": "http",
            "server": ("t", 80),
        }
        self.assertEqual(auth._extract_api_key(Request(scope)), "hdr")

    def test_middleware_rejects_query_key_on_normal_route(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            app = FastAPI()
            app.add_middleware(auth.ApiKeyMiddleware)

            @app.get("/api/sources")
            def sources():
                return {"ok": True}

            @app.get("/api/sources/{sid}/poster")
            def poster(sid: int):
                return {"ok": sid}

            with patch.object(auth, "get_config", return_value=cfg):
                c = TestClient(app)
                self.assertEqual(c.get(f"/api/sources?apikey={cfg.api_key}").status_code, 401)
                self.assertEqual(c.get("/api/sources", headers={"X-Api-Key": cfg.api_key}).status_code, 200)
                self.assertEqual(c.get(f"/api/sources/1/poster?apikey={cfg.api_key}").status_code, 200)
                self.assertEqual(c.get("/api/sources/1/poster?apikey=wrong").status_code, 401)


class CorsAndHeadersTests(unittest.TestCase):
    def _client(self, extra=None):
        app = FastAPI()
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=ws.cors_origin_regex(extra or []),
            allow_credentials=False,
            allow_methods=ws.CORS_METHODS,
            allow_headers=ws.CORS_HEADERS,
        )
        app.add_middleware(ws.SecurityHeadersMiddleware)

        @app.get("/api/ping")
        def ping():
            return {"ok": True}

        return TestClient(app)

    def test_allowed_and_blocked_origins(self) -> None:
        c = self._client(["https://hub.example.com/"])
        allowed = [
            "http://localhost:5173", "https://localhost", "capacitor://localhost", "ionic://localhost",
            "http://127.0.0.1:8199", "http://192.168.1.50:3000", "http://10.0.0.5", "http://172.20.1.1:80",
            "https://hub.example.com",
        ]
        blocked = [
            "https://evil.example", "http://localhost.evil.com", "http://192.168.1.50.evil.com",
            "http://172.32.0.1", "http://11.0.0.1", "null", "https://hub.example.com.evil.io",
        ]
        for origin in allowed:
            r = c.get("/api/ping", headers={"Origin": origin})
            self.assertEqual(r.headers.get("access-control-allow-origin"), origin, origin)
        for origin in blocked:
            r = c.get("/api/ping", headers={"Origin": origin})
            self.assertIsNone(r.headers.get("access-control-allow-origin"), origin)
            self.assertNotEqual(r.headers.get("access-control-allow-origin"), "*")

    def test_preflight_allows_api_key_header(self) -> None:
        c = self._client()
        r = c.options(
            "/api/ping",
            headers={
                "Origin": "capacitor://localhost",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-api-key, content-type",
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn("x-api-key", r.headers["access-control-allow-headers"].lower())

    def test_normalize_origin(self) -> None:
        self.assertEqual(ws.normalize_origin("HTTPS://Hub.Example.com:8443/"), "https://hub.example.com:8443")
        for bad in ("", "hub.example.com", "https://hub.example.com/path", "ftp://x", "javascript:alert(1)"):
            self.assertEqual(ws.normalize_origin(bad), "", bad)

    def test_security_headers_present_even_on_preflight(self) -> None:
        c = self._client()
        for r in (
            c.get("/api/ping"),
            c.options("/api/ping", headers={"Origin": "http://localhost", "Access-Control-Request-Method": "GET"}),
        ):
            h = {k.lower(): v for k, v in r.headers.items()}
            self.assertEqual(h["x-content-type-options"], "nosniff")
            self.assertEqual(h["referrer-policy"], "no-referrer")
            self.assertEqual(h["x-frame-options"], "DENY")
            self.assertIn("frame-ancestors 'none'", h["content-security-policy"])

    def test_csp_allows_what_the_ui_needs(self) -> None:
        csp = ws.CONTENT_SECURITY_POLICY
        self.assertIn("fonts.googleapis.com", csp)
        self.assertIn("fonts.gstatic.com", csp)
        self.assertRegex(csp, r"img-src [^;]*https:")
        self.assertRegex(csp, r"style-src [^;]*'unsafe-inline'")
        self.assertNotRegex(csp, r"script-src [^;]*unsafe")

    def test_spa_shell_bootstrap_script_carries_matching_nonce(self) -> None:
        from app import main as appmain

        html = "<html><head><title>t</title></head><body></body></html>"
        cfg = _cfg("x", port=8199, instance_name="")
        with patch.object(appmain, "get_config", return_value=cfg), patch.object(
            appmain, "ensure_auth_credentials", return_value=cfg
        ), patch.object(auth, "get_config", return_value=cfg):
            cfg.username = "</script><script>alert(1)</script>"
            cfg.password_hash = "x"
            resp = appmain._html_with_csp(html, _req("127.0.0.1", path="/"))  # noqa: SLF001
        body = resp.body.decode()
        csp = resp.headers["content-security-policy"]
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        self.assertIn(f'<script nonce="{nonce}">', body)
        self.assertEqual(body.count("<script"), 1)  # username could not break out
        self.assertEqual(resp.headers["cache-control"], "no-store")

    def test_built_ui_has_no_inline_scripts_or_foreign_hosts(self) -> None:
        index = ROOT.parent / "frontend" / "dist" / "index.html"
        if not index.is_file():
            self.skipTest("frontend not built")
        html = index.read_text(encoding="utf-8")
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
            attrs, body = m.groups()
            if "src=" not in attrs:
                self.assertEqual(body.strip(), "", "inline script would be blocked by CSP")
        hosts = set(re.findall(r"https?://([^/\"'\s]+)", html))
        self.assertTrue(hosts <= {"fonts.googleapis.com", "fonts.gstatic.com"}, hosts)


if __name__ == "__main__":
    unittest.main()
