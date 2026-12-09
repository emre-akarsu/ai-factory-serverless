from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest

from factory.control import Control
from factory.store import Store

SCOPE = ("demo", "mobile", "anna")


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "control.sqlite"
        self.store = Store(self.path)
        self.control = Control(self.store)

    def test_dry_run_and_manual_approval(self):
        draft = self.control.invoke(*SCOPE, "Dry run set CRM account northstar stage pilot")
        self.assertEqual(draft["operation"], "dry_run")
        self.assertIsNone(self.control.account(*SCOPE, "northstar"))
        self.assertEqual(self.control.run_next(*SCOPE)["status"], "empty")
        digest = draft["proposal"]
        self.assertEqual(self.control.invoke(*SCOPE, f"Approve proposal {digest}")["status"], "queued")
        self.assertIsNone(self.control.receipt(*SCOPE, digest))
        self.assertEqual(self.control.invoke(*SCOPE, "Run next approved job")["status"], "done")
        self.assertEqual(self.control.invoke(*SCOPE, "Show CRM account northstar")["account"]["version"], 1)
        self.assertEqual(self.control.invoke(*SCOPE, f"Show receipt {digest}")["receipt"]["stage"], "pilot")

    def test_restarts_concurrent_delivery_and_replayed_approvals(self):
        digest = self.control.propose(*SCOPE, "tandem", "active")["proposal"]
        self.control.approve(*SCOPE, digest)
        reopened = Control(Store(self.path))
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(lambda _: reopened.run_next(*SCOPE)["status"], range(12)))
        self.assertEqual(statuses.count("done"), 1)
        self.assertEqual(statuses.count("empty"), 11)
        self.assertEqual(reopened.approve(*SCOPE, digest)["status"], "done")
        self.assertEqual(reopened.account(*SCOPE, "tandem")["version"], 1)
        self.assertEqual(reopened.receipt(*SCOPE, digest)["version"], 1)

    def test_process_crash_between_effect_and_receipt_then_retry(self):
        digest = self.control.propose(*SCOPE, "northstar", "pilot")["proposal"]
        self.control.approve(*SCOPE, digest)
        script = """
import os, sys
from factory import control
from factory.store import Store
control._store_object = lambda *args: os._exit(77)
control.Control(Store(sys.argv[1])).run_next(*sys.argv[2:])
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.path), *SCOPE],
                                cwd=Path(__file__).resolve().parents[1], check=False)
        self.assertEqual(result.returncode, 77)
        self.assertIsNone(self.control.account(*SCOPE, "northstar"))
        self.assertIsNone(self.control.receipt(*SCOPE, digest))
        self.assertEqual(self.control.run_next(*SCOPE)["status"], "done")
        self.assertEqual(self.control.account(*SCOPE, "northstar")["version"], 1)

    def test_scope_binds_proposal_queue_accounts_receipts_and_objects(self):
        digest = self.control.propose(*SCOPE, "northstar", "pilot")["proposal"]
        self.control.approve(*SCOPE, digest)
        for alternate in (("other", "mobile", "anna"), ("demo", "other", "anna"), ("demo", "mobile", "other")):
            self.assertNotEqual(digest, self.control.propose(*alternate, "northstar", "pilot")["proposal"])
            self.assertFalse(self.control.approve(*alternate, digest)["ok"])
            self.assertEqual(self.control.run_next(*alternate)["status"], "empty")
        result = self.control.run_next(*SCOPE)
        for alternate in (("other", "mobile", "anna"), ("demo", "other", "anna"), ("demo", "mobile", "other")):
            self.assertIsNone(self.control.receipt(*alternate, digest))
            self.assertIsNone(self.control.account(*alternate, "northstar"))
            self.assertIsNone(self.control.get_object(*alternate, result["object_digest"]))

    def test_stale_draft_and_tampered_payload_do_not_execute(self):
        drafts = [self.control.propose(*SCOPE, "tandem", stage)["proposal"] for stage in ("pilot", "active")]
        for digest in drafts:
            self.control.approve(*SCOPE, digest)
        self.assertEqual(self.control.run_next(*SCOPE)["status"], "done")
        self.assertEqual(self.control.run_next(*SCOPE)["status"], "stale")
        self.assertEqual(self.control.account(*SCOPE, "tandem")["stage"], "pilot")
        third = self.control.propose(*SCOPE, "tandem", "closed")["proposal"]
        with closing(self.store._connect()) as conn, conn:
            conn.execute("UPDATE factory_proposals SET stage='active' WHERE digest=?", (third,))
        self.assertFalse(self.control.approve(*SCOPE, third)["ok"])

    def test_tamper_after_approval_is_rejected(self):
        digest = self.control.propose(*SCOPE, "tandem", "active")["proposal"]
        self.control.approve(*SCOPE, digest)
        with closing(self.store._connect()) as conn, conn:
            conn.execute("UPDATE factory_proposals SET stage='closed' WHERE digest=?", (digest,))
        self.assertEqual(self.control.run_next(*SCOPE)["status"], "stale")
        self.assertIsNone(self.control.receipt(*SCOPE, digest))

    def test_scoped_blob_round_trip_bounds_and_erasure(self):
        payload = b"scoped binary\x00"
        digest = hashlib.sha256(payload).hexdigest()
        self.assertEqual(self.control.put_object(*SCOPE, payload), digest)
        self.assertEqual(self.control.put_object(*SCOPE, payload), digest)
        self.assertEqual(self.control.get_object(*SCOPE, digest), payload)
        with self.assertRaises(ValueError):
            self.control.put_object(*SCOPE, b"x"*65537)
        other = ("demo", "mobile", "other")
        self.control.put_object(*other, payload)
        proposal = self.control.propose(*SCOPE, "tandem", "active")["proposal"]
        self.control.approve(*SCOPE, proposal)
        self.control.run_next(*SCOPE)
        self.control.forget(*SCOPE)
        self.assertIsNone(self.control.get_object(*SCOPE, digest))
        self.assertIsNone(self.control.account(*SCOPE, "tandem"))
        self.assertIsNone(self.control.receipt(*SCOPE, proposal))
        self.assertFalse(self.control.approve(*SCOPE, proposal)["ok"])
        self.assertEqual(self.control.get_object(*other, digest), payload)

    def test_in_memory_store_shares_connection_with_control(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        service = Control(store)
        proposal = service.propose(*SCOPE, "tandem", "active")["proposal"]
        service.approve(*SCOPE, proposal)
        self.assertEqual(service.run_next(*SCOPE)["status"], "done")

    def test_unsupported_command_cannot_execute(self):
        self.assertIsNone(self.control.invoke(*SCOPE, "set CRM account northstar stage pilot"))
        self.assertIsNone(self.control.invoke(*SCOPE, "Approve proposal any"))
