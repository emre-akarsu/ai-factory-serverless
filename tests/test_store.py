import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from factory.store import Store


class StoreTests(unittest.TestCase):
    scope = ("tenant-a", "app-1", "user-1")
    neighbours = (
        ("tenant-b", "app-1", "user-1"),
        ("tenant-a", "app-2", "user-1"),
        ("tenant-a", "app-1", "user-2"),
    )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.sqlite"
        self.store = Store(self.path)

    def test_json_upsert_survives_reopen(self):
        self.store.put_memory(*self.scope, "memo", "old")
        self.store.put_memory(*self.scope, "memo", {"skills": ["read", "cite"]})
        self.assertEqual(Store(self.path).get_memory(*self.scope, "memo"), {"skills": ["read", "cite"]})
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_all_scope_dimensions_and_atomic_logical_removal(self):
        for scope in (self.scope, *self.neighbours):
            self.store.put_memory(*scope, "k", list(scope))
            self.store.put_cache(*scope, "k", list(scope), 120)
            self.assertTrue(self.store.claim(*scope, "k"))
            self.store.audit(*scope, "agent.run", {"success": True})
        self.store.forget(*self.scope)
        self.assertIsNone(self.store.get_memory(*self.scope, "k"))
        self.assertIsNone(self.store.get_cache(*self.scope, "k"))
        self.assertTrue(self.store.claim(*self.scope, "k"))
        for scope in self.neighbours:
            self.assertEqual(self.store.get_memory(*scope, "k"), list(scope))
            self.assertEqual(self.store.get_cache(*scope, "k"), list(scope))
            self.assertFalse(self.store.claim(*scope, "k"))
        with sqlite3.connect(self.path) as conn:
            remaining = set(conn.execute("SELECT tenant, app, subject FROM audit_log"))
        self.assertEqual(remaining, set(self.neighbours))

    def test_cache_expiry_boundary_refresh_and_sweep(self):
        with patch("factory.store.time.time", return_value=100):
            self.store.put_cache(*self.scope, "k", "initial", 5)
        with patch("factory.store.time.time", return_value=104):
            self.assertEqual(self.store.get_cache(*self.scope, "k"), "initial")
            self.store.put_cache(*self.scope, "k", "new", 10)
        with patch("factory.store.time.time", return_value=113.99):
            self.assertEqual(self.store.get_cache(*self.scope, "k"), "new")
        with patch("factory.store.time.time", return_value=114):
            self.assertIsNone(self.store.get_cache(*self.scope, "k"))
            self.store.put_cache(*self.scope, "another", "value", 0)
            self.assertIsNone(self.store.get_cache(*self.scope, "another"))
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT key FROM cache").fetchall(), [("another",)])

    def test_concurrent_claim_on_one_file(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.store.claim(*self.scope, "once"), range(24)))
        self.assertEqual(results.count(True), 1)
        self.assertFalse(Store(self.path).claim(*self.scope, "once"))

    def test_audit_omits_sensitive_content_even_under_known_names(self):
        self.store.audit(*self.scope, "guard.block", {
            "prompt": "private", "cache_hit": True, "input_tokens": "private",
            "latency_ms": float("inf"), "steps": 3,
        })
        with sqlite3.connect(self.path) as conn:
            event, details = conn.execute("SELECT event, details FROM audit_log").fetchone()
        self.assertEqual(event, "guard.block")
        self.assertEqual(json.loads(details), {"cache_hit": True, "steps": 3})
        with self.assertRaises(ValueError):
            self.store.audit(*self.scope, "raw event with user text", {})

    def test_validation_and_sql_bindings(self):
        key = "x'; DELETE FROM memory;--"
        self.store.put_memory(*self.scope, key, "literal")
        self.assertEqual(self.store.get_memory(*self.scope, key), "literal")
        with self.assertRaises(ValueError):
            self.store.put_memory("", "app", "user", "k", "bad")
        for invalid in [float("nan"), float("inf"), -1, True, "1"]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.put_cache(*self.scope, "k", "bad", invalid)

    def test_in_memory_instances_are_private(self):
        first, second = Store(":memory:"), Store(":memory:")
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        first.put_memory(*self.scope, "k", "answer")
        self.assertEqual(first.get_memory(*self.scope, "k"), "answer")
        self.assertIsNone(second.get_memory(*self.scope, "k"))

    def test_in_memory_concurrent_claim_and_close(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: store.claim(*self.scope, "once"), range(24)))
        self.assertEqual(results.count(True), 1)
        store.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            store.claim(*self.scope, "another")
