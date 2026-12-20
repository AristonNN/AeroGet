"""本地接收服务的最小自动化测试。"""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from myidm.core.local_api import api_config_path, load_or_create_api_config, LocalApiServer  # noqa: E402


class LocalApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.calls: list[dict] = []

        def on_add(payload: dict) -> dict:
            cls.calls.append(payload)
            return {"ok": True, "id": len(cls.calls), "status": "queued"}

        cls.srv = LocalApiServer("unit-test-token-12345", 0, on_add)
        cls.port = cls.srv.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.srv.stop()

    def request(self, method: str, path: str, token: str | None = None, body: dict | None = None,
                origin: str | None = None, raw: bytes | None = None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token is not None:
            req.add_header("X-AeroGet-Token", token)
        if body is not None or raw is not None:
            req.add_header("Content-Type", "application/json")
        if origin is not None:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_ping_requires_token(self) -> None:
        self.assertEqual(self.request("GET", "/ping")[0], 401)
        status, data = self.request("GET", "/ping", "unit-test-token-12345")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["name"], "AeroGet")

    def test_web_origin_rejected(self) -> None:
        status, _ = self.request("GET", "/ping", "unit-test-token-12345", origin="https://example.com")
        self.assertEqual(status, 403)

    def test_extension_origin_allowed(self) -> None:
        status, _ = self.request("GET", "/ping", "unit-test-token-12345", origin="chrome-extension://abc")
        self.assertEqual(status, 200)

    def test_add_valid_and_bad_scheme(self) -> None:
        status, data = self.request("POST", "/add", "unit-test-token-12345", {
            "url": "https://example.com/a.zip", "page_url": "https://example.com/p",
        })
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.request("POST", "/add", "unit-test-token-12345", {"url": "ftp://x/a"})[0], 400)

    def test_body_too_large(self) -> None:
        status, _ = self.request("POST", "/add", "unit-test-token-12345", raw=b"{" + b"a" * 17000 + b"}")
        self.assertEqual(status, 413)

    def test_config_round_trip(self) -> None:
        cfg = load_or_create_api_config()
        self.assertIn("token", cfg)
        self.assertTrue(api_config_path().exists())


if __name__ == "__main__":
    unittest.main()
