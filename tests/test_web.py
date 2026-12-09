import asyncio
import json
import tempfile
import hashlib
import http.client
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch
from pathlib import Path

from factory.web import MAX_BODY, make_asgi, make_server

TOKEN = "fixture-only-operator-token"
HEADERS = [(b"authorization", ("Bearer " + TOKEN).encode()),
           (b"content-type", b"application/json")]


class WebTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = str(Path(temp.name) / "test.sqlite")
        self.app = make_asgi(self.db_path, TOKEN)

    def request(self, path, data=None, headers=None, method="POST", chunks=None):
        if chunks is None:
            chunks = [json.dumps(data).encode()]
        remaining = list(chunks)
        sent = []

        async def receive():
            chunk = remaining.pop(0)
            return {"type": "http.request", "body": chunk, "more_body": bool(remaining)}

        async def send(message):
            sent.append(message)

        asyncio.run(self.app({"type": "http", "path": path, "method": method,
                              "headers": HEADERS if headers is None else headers}, receive, send))
        return sent[0]["status"], dict(sent[0]["headers"]), sent[1]["body"]

    def test_only_public_page_and_liveness(self):
        status, headers, body = self.request("/", headers=[], method="GET")
        self.assertEqual(status, 200)
        self.assertIn(b"Ops assistant", body)
        self.assertIn(b"sha256-", headers[b"content-security-policy"])
        self.assertNotIn(TOKEN.encode(), body)
        self.assertNotIn(b".innerHTML", body)
        self.assertEqual(self.request("/healthz", headers=[], method="GET")[0], 200)
        self.assertEqual(self.request("/missing")[0], 404)

    def test_bearer_required_for_read_and_delete(self):
        for path in ("/v1/ask", "/v1/forget"):
            for headers in ([], [(b"authorization", b"Bearer incorrect")], [*HEADERS, HEADERS[0]]):
                with self.subTest(path=path, headers=len(headers)):
                    self.assertEqual(self.request(path, {}, headers)[0], 401)
        self.assertEqual(self.request("/v1/ask", method="GET")[0], 405)

    def test_content_media_and_boundary(self):
        self.assertEqual(self.request("/v1/ask", headers=[HEADERS[0]])[0], 415)
        self.assertEqual(self.request("/v1/ask", chunks=[b"x" * MAX_BODY, b"x"])[0], 413)
        self.assertEqual(self.request("/v1/ask", headers=HEADERS+[(b"content-length", b"-1")])[0], 400)
        for payload in (["a"], {"prompt": " "}, {"prompt": "x" * 4001}, {"prompt": "\ud800"}):
            self.assertEqual(self.request("/v1/ask", payload)[0], 400)
        self.assertEqual(self.request("/v1/ask", chunks=[b"{oops"])[0], 400)

    def test_client_cannot_select_scope_or_disable_guards(self):
        for key in ("tenant", "app", "user", "features"):
            with self.subTest(key=key):
                self.assertEqual(self.request("/v1/ask", {"prompt": "hello", key: "override"})[0], 400)
                self.assertEqual(self.request("/v1/forget", {key: "override"})[0], 400)

    def test_complete_request_over_asgi(self):
        status, headers, body = self.request("/v1/ask", chunks=[b'{"prompt":', b'"What is the Atlas recovery window?"}'])
        self.assertEqual(status, 200)
        self.assertIn("24 hours", json.loads(body)["answer"])
        self.assertIn("atlas", json.loads(body)["citations"])
        self.assertEqual(headers[b"cache-control"], b"no-store")

    def test_memory_and_erase_share_authenticated_scope(self):
        self.assertEqual(self.request("/v1/ask", {"prompt": "Remember my region is Dublin"})[0], 200)
        def recall():
            return json.loads(self.request("/v1/ask", {"prompt": "What is my region?"})[2])["answer"]
        self.assertIn("Dublin", recall())
        self.assertEqual(self.request("/v1/forget", {})[0], 200)
        self.assertNotIn("Dublin", recall())

    def test_server_profile_applies_on_ask(self):
        profile = Path(self.db_path).with_suffix(".json")
        profile.write_text(json.dumps({"features": {"rag": False}}))
        with patch.dict("os.environ", {"FACTORY_MANIFEST": str(profile)}):
            self.app = make_asgi(self.db_path, TOKEN)
        status, _, body = self.request("/v1/ask", {"prompt": "What is the Atlas recovery window?"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["citations"], [])
        self.assertNotIn("24 hours", json.loads(body)["answer"])

    def test_quota_is_persistent_across_service_restarts(self):
        from factory.governance import Governance
        quota = Governance(self.db_path + ".governance.sqlite")
        with patch("factory.governance.time.time", return_value=120):
            for _ in range(60):
                self.assertTrue(quota.allow_request("demo", "ops", "operator", limit=60, window_seconds=60))
            self.app = make_asgi(self.db_path, TOKEN)
            self.assertEqual(self.request("/v1/ask", {"prompt": "hello"})[0], 429)
        with patch("factory.governance.time.time", return_value=180):
            self.assertEqual(self.request("/v1/ask", {"prompt": "hello"})[0], 200)

    def test_live_http_concurrent_principals_and_revocation(self):
        registry = Path(self.db_path).with_suffix(".json")
        secrets = {"alpha": "test-token-for-tenant-alpha", "beta": "test-token-for-tenant-beta",
                   "support": "test-token-for-viewer-only"}
        entries = [{"token_sha256": hashlib.sha256(raw.encode()).hexdigest(), "tenant": name,
                    "app": "ops", "user": "same-user", "role": "viewer" if name == "support" else "operator"}
                   for name, raw in secrets.items()]
        def publish(principals):
            update = registry.with_suffix(".new")
            update.write_text(json.dumps({"version": 1, "principals": principals}))
            update.replace(registry)
        publish(entries)
        with patch.dict("os.environ", {"FACTORY_PRINCIPALS_FILE": str(registry)}):
            server = make_server(("127.0.0.1", 0), self.db_path, TOKEN)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

        def post(name, path, data):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request("POST", path, json.dumps(data), {"Authorization": "Bearer " + secrets[name],
                               "Content-Type": "application/json"})
                result = client.getresponse()
                return result.status, json.loads(result.read())
            finally:
                client.close()

        def exercise(pair):
            name, region = pair
            self.assertEqual(post(name, "/v1/ask", {"prompt": "Remember my region is " + region})[0], 200)
            return post(name, "/v1/ask", {"prompt": "What is my region?"})[1]["answer"]

        with ThreadPoolExecutor(max_workers=2) as threads:
            answers = list(threads.map(exercise, [("alpha", "Dublin"), ("beta", "Lima")]))
        self.assertIn("Dublin", answers[0])
        self.assertIn("Lima", answers[1])
        self.assertEqual(post("support", "/v1/ask", {"prompt": "Remember my region is Lima"})[0], 403)
        self.assertEqual(post("support", "/v1/forget", {})[0], 403)
        self.assertEqual(post("support", "/v1/ask", {"prompt": "Who owns Orion?"})[0], 200)
        publish(entries[1:])
        for path, data in [("/v1/ask", {"prompt": "What is my region?"}), ("/v1/forget", {})]:
            self.assertEqual(post("alpha", path, data)[0], 401)
        self.assertIn("Lima", post("beta", "/v1/ask", {"prompt": "What is my region?"})[1]["answer"])
        secrets["fallback"] = TOKEN
        self.assertEqual(post("fallback", "/v1/forget", {})[0], 401)
        registry.write_text("{}")
        self.assertEqual(post("beta", "/v1/forget", {})[0], 503)

    def test_configuration_fails_closed(self):
        with self.assertRaises(ValueError):
            make_asgi(self.db_path, "")
