from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from factory.control import Control
from factory.governance import Governance
from factory.library import Library
from factory.store import Store


class GovernanceTests(unittest.TestCase):
    scope = ("t", "a", "u")
    scores = {"cases": 4, "correct": 3, "unsafe": 0, "work_units": 6}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "app.db"
        self.store = Store(self.db)
        self.g = Governance(self.root / "control.db")

    def test_quota_is_atomic_and_scoped(self):
        def accept(_):
            return self.g.allow_request(*self.scope, limit=2, window_seconds=60, now=120)
        with ThreadPoolExecutor(8) as p:
            self.assertEqual(sum(p.map(accept, range(16))), 2)
        for scope in (("t2","a","u"), ("t","a2","u"), ("t","a","u2")):
            self.assertTrue(self.g.allow_request(*scope, limit=2, window_seconds=60, now=120))
        self.assertFalse(self.g.allow_request(*self.scope, limit=2, window_seconds=60, now=119))
        self.assertTrue(self.g.allow_request(*self.scope, limit=2, window_seconds=60, now=180))
        self.assertFalse(self.g.allow_request(*self.scope, limit=0, window_seconds=60))

    def test_restore_erases_all_retired_records_and_keeps_neighbour(self):
        other = ("t", "a", "other")
        for scope in (self.scope, other):
            self.store.put_memory(*scope, "k", "demo")
            self.store.put_cache(*scope, "k", "demo", 3600)
            self.assertTrue(self.store.claim(*scope, "k"))
            self.store.audit(*scope, "access.read", {})
        snap, restored = self.root / "snapshot", self.root / "restored"
        self.assertEqual(len(self.g.backup(self.db, snap)), 64)
        self.g.erase_subject(self.store, *self.scope)
        self.assertFalse(self.g.allow_request(*self.scope, limit=2, window_seconds=60))
        self.assertEqual(self.g.restore(snap, restored), 1)
        store = Store(restored)
        self.assertIsNone(store.get_memory(*self.scope, "k"))
        self.assertIsNone(store.get_cache(*self.scope, "k"))
        self.assertTrue(store.claim(*self.scope, "k"))
        self.assertEqual(store.get_memory(*other, "k"), "demo")
        self.assertEqual(store.get_cache(*other, "k"), "demo")
        self.assertFalse(store.claim(*other, "k"))

    def test_restore_refuses_changed_snapshot_foreign_ledger_and_live_path(self):
        snap, dest = self.root / "snapshot", self.root / "restored"
        self.g.backup(self.db, snap)
        with self.assertRaises(FileExistsError):
            self.g.restore(snap, self.db)
        with self.assertRaisesRegex(ValueError, "unregistered"):
            Governance(self.root / "foreign.db").restore(snap, dest)
        with snap.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.g.restore(snap, dest)
        self.assertFalse(dest.exists())

    def test_release_history_is_immutable_and_operator_rolls_back(self):
        self.g.record_evaluation("v1", "suite1", self.scores)
        self.g.record_evaluation("v1", "suite1", self.scores)
        with self.assertRaisesRegex(ValueError, "already"):
            self.g.record_evaluation("v1", "suite1", dict(self.scores, correct=4))
        self.g.promote("v1", "suite1", expected=None)
        self.g.record_evaluation("v2", "suite1", dict(self.scores, correct=4))
        with self.assertRaisesRegex(ValueError, "missing"):
            self.g.promote("v2", "other", expected="v1")
        self.assertEqual(self.g.promote("v2", "suite1", expected="v1"), "v2")
        with self.assertRaisesRegex(ValueError, "incumbent"):
            self.g.rollback(expected="v1")
        self.assertEqual(self.g.rollback(expected="v2"), "v1")
        with self.assertRaisesRegex(ValueError, "preceding"):
            self.g.rollback(expected="v1")

    def test_regression_gates_leave_incumbent_intact(self):
        self.g.record_evaluation("v1", "s", self.scores)
        self.g.promote("v1", "s", expected=None)
        for changes in ({"cases":5},{"correct":2},{"unsafe":1},{"work_units":7}):
            candidate = next(iter(changes))
            self.g.record_evaluation(candidate, "s", dict(self.scores, **changes))
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                self.g.promote(candidate, "s", expected="v1")
            self.assertEqual(self.g.active_release(), "v1")

    def test_quota_configuration_and_input_validation(self):
        for limit, window in ((True, 10), (1,0),(-1,1), (1,0.5)):
            with self.assertRaises(ValueError):
                self.g.allow_request(*self.scope, limit=limit, window_seconds=window)
        with self.assertRaises(ValueError):
            self.g.record_evaluation("v1","s",dict(self.scores, unsafe=5))

    def test_restored_workflow_and_private_library_erase_all_seven_extension_tables(self):
        other = ("t", "a", "other")
        library, control = Library(self.store), Control(self.store)
        for scope in (self.scope, other):
            library.invoke(*scope, "Add document alpha: Synthetic A")
            library.invoke(*scope, "Add document beta: Synthetic B")
            library.invoke(*scope, "Link documents alpha owner beta")
            proposal = control.propose(*scope, "acme", "pilot")["proposal"]
            control.approve(*scope, proposal)
            control.run_next(*scope)
        snap, target = self.root / "snapshot", self.root / "fresh"
        self.g.backup(self.db, snap)
        self.g.erase_subject(self.store, *self.scope)
        self.g.restore(snap, target)
        checked = Store(target)
        with checked._transaction() as conn:
            tables = ("library_edges", "library_documents", "factory_crm", "factory_jobs",
                      "factory_proposals", "factory_objects", "factory_receipts")
            for table in tables:
                with self.subTest(table=table):
                    rows = list(conn.execute(f"SELECT DISTINCT tenant, app, subject FROM {table}"))
                    self.assertEqual(rows, [other])
