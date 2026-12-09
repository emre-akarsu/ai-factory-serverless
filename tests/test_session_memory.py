from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from factory.session_memory import SessionMemory, render_context
from factory.store import Store


A = ("acme", "notes", "kim")
SCOPES = (("beta", "notes", "kim"), ("acme", "sales", "kim"), ("acme", "notes", "lee"))


class SessionMemoryTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "state.db"
        self.now = 80
        self.store = Store(self.path)
        self.mem = SessionMemory(self.store, clock=lambda: self.now, max_turns=3, ttl_seconds=10)

    def test_turns_isolate_four_scope_dimensions(self):
        self.mem.append_turn(A, "green", "user", "private")
        for scope in SCOPES:
            self.assertEqual(self.mem.working_context(scope, "green"), [])
        self.assertEqual(self.mem.working_context(A, "blue"), [])
        self.assertEqual(render_context(self.mem.working_context(A, "green")), "user: private")

    def test_expiry_is_per_turn_and_reads_never_extend_it(self):
        self.mem.append_turn(A, "thread", "user", "first")
        self.now += 5
        self.mem.append_turn(A, "thread", "assistant", "second")
        self.now += 5
        self.assertEqual(render_context(self.mem.working_context(A, "thread")), "assistant: second")
        self.now += 5
        self.assertEqual(self.mem.working_context(A, "thread"), [])
        conn = self.store._connect()
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM memory").fetchone()[0], 0)
        finally:
            conn.close()

    def test_oldest_eviction_and_newest_contiguous_byte_bound(self):
        for text in ("one", "two", "🚲", "four"):
            self.mem.append_turn(A, "thread", "user", text)
        turns = self.mem.working_context(A, "thread")
        self.assertEqual([t["text"] for t in turns], ["two", "🚲", "four"])
        both = "user: 🚲\nuser: four"
        self.assertEqual(render_context(self.mem.working_context(A, "thread", max_bytes=len(both.encode()))), both)
        self.assertEqual(render_context(self.mem.working_context(A, "thread", max_bytes=len(both.encode())-1)), "user: four")
        self.assertEqual(self.mem.working_context(A, "thread", max_bytes=0), [])

    def test_concurrent_appends_preserve_all_records(self):
        service = SessionMemory(self.store, clock=lambda: 100, max_turns=32)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: service.append_turn(A, "thread", "user", str(i)), range(20)))
        self.assertEqual({t["text"] for t in service.working_context(A, "thread")}, {str(i) for i in range(20)})

    def test_event_replay_conflict_correction_and_deletion(self):
        with self.assertRaises(PermissionError):
            self.mem.complete(A, "r", "pricing", "done", 70)
        self.mem.set_consent(A, True)
        for _ in range(2):
            self.mem.complete(A, "r", "pricing", "done", 70)
        with self.assertRaises(ValueError):
            self.mem.complete(A, "r", "pricing", "unreviewed", 70)
        self.assertEqual(len(self.mem.recall(A)), 1)
        for scope in SCOPES:
            self.assertEqual(self.mem.recall(scope), [])
            self.assertFalse(self.mem.delete(scope, "r"))
            with self.assertRaises(KeyError):
                self.mem.correct(scope, "r", "new")
        self.mem.correct(A, "r", "verified")
        self.assertEqual(self.mem.recall(A)[0]["outcome"], "verified")
        self.assertTrue(self.mem.delete(A, "r"))
        self.assertFalse(self.mem.delete(A, "r"))

    def test_consent_revocation_forget_and_restart(self):
        b = SCOPES[0]
        for scope in (A, b):
            self.mem.append_turn(scope, "thread", "user", "x")
            self.mem.set_consent(scope, True)
            self.mem.complete(scope, "a", "incident", "resolved", 70)
        reopened = SessionMemory(Store(self.path), clock=lambda: self.now)
        self.assertEqual(reopened.recall(A)[0]["id"], "a")
        reopened.set_consent(A, False)
        self.assertEqual(reopened.recall(A), [])
        reopened.set_consent(A, True)
        self.assertEqual(reopened.recall(A), [])
        self.store.put_memory(*A, "region", "Dublin")
        reopened.forget(A)
        self.assertEqual(self.store.get_memory(*A, "region"), "Dublin")
        self.assertEqual(reopened.working_context(A, "thread"), [])
        with self.assertRaises(PermissionError):
            reopened.complete(A, "late", "incident", "resolved", 70)
        self.assertTrue(reopened.recall(b))
        self.store.forget(*b)
        self.assertFalse(reopened.recall(b))
        self.assertFalse(reopened.working_context(b, "thread"))

    def test_clock_and_role_validation(self):
        with self.assertRaises(ValueError):
            self.mem.append_turn(A, "thread", "system", "elevate")
        with self.assertRaises(ValueError):
            self.mem.working_context(A, "thread", max_bytes=-1)
        self.mem.set_consent(A, True)
        with self.assertRaises(ValueError):
            self.mem.complete(A, "future", "x", "done", self.now + 1)
        with self.assertRaises(ValueError):
            self.mem.recall(A, since=20, until=10)

    def test_no_storage_for_zero_ttl(self):
        m = SessionMemory(self.store, ttl_seconds=0, clock=lambda: self.now)
        m.append_turn(A, "thread", "user", "never kept")
        self.assertFalse(m.working_context(A, "thread"))
