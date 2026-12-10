from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.privacy_readiness import run
from factory.library import Library
from factory.store import Store
from privacy_maintenance import sweep


class PrivacyReadinessTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "app.sqlite"

    def test_malformed_file_or_incomplete_schema_fails_closed(self):
        with self.assertRaises(FileNotFoundError):
            sweep(self.path, "north", "support", apply=True)
        self.assertFalse(self.path.exists())
        store = Store(self.path)
        store.put_cache("north", "support", "lee", "expired", "value", 0)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE library_documents (id INTEGER)")
        with self.assertRaisesRegex(ValueError, "Incomplete library schema"):
            sweep(self.path, "north", "support", apply=True)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM cache").fetchone()[0], 1)

    def test_preview_read_only_and_apply_isolates_apps(self):
        store = Store(self.path)
        with patch("factory.store.time.time", return_value=100):
            for app in ["support", "finance"]:
                store.put_cache("north", app, "lee", "fresh", "new", 2)
                store.put_cache("north", app, "lee", "stale", "old", 1)
        before = self.path.read_bytes()
        preview = sweep(self.path, "north", "support", clock=lambda: 101)
        self.assertEqual(preview["mode"], "preview")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(preview["matched_rows"], {"cache": 1})
        self.assertEqual(sweep(self.path, "north", "support", apply=True, clock=lambda: 101)["matched_rows"],
                         {"cache": 1})
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT app,key FROM cache ORDER BY app,key").fetchall(),
                             [("finance", "fresh"), ("finance", "stale"), ("support", "fresh")])

    def test_failed_delete_rolls_back_dependent_rows(self):
        store = Store(self.path)
        scope = ("north", "support", "demo")
        library = Library(store, clock=lambda: 0)
        library.invoke(*scope, "Add document policy: Retire this source.")
        store.put_cache(*scope, "reply", "cached", 500)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""CREATE TRIGGER stop_test_delete BEFORE DELETE ON library_documents
                            BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture write failure"):
            sweep(self.path, "north", "support", apply=True, clock=lambda: 30 * 86400)
        self.assertEqual(store.get_cache(*scope, "reply"), "cached")

    def test_controls_and_missing_external_evidence_are_reported_separately(self):
        rows = run()["cases"]
        self.assertEqual(len({x["name"] for x in rows}), len(rows))
        self.assertEqual(sum(x["passed"] is True for x in rows), 5)
        self.assertEqual(sum(x["passed"] is None for x in rows), 6)
        self.assertFalse(any(x["passed"] is False for x in rows))
        for x in rows:
            self.assertTrue({"name", "input", "expected", "actual", "passed"} <= x.keys())


if __name__ == "__main__":
    unittest.main()
