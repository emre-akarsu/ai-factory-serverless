from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import admin
from factory.engine import Engine
from factory.governance import Governance


class AdminTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "app.db"
        self.snapshot = self.root / "snapshot.db"
        self.target = self.root / "fresh.db"
        self.scope = {"tenant": "synthetic", "app": "ops", "user": "retired"}
        self.other = {**self.scope, "user":"keeper"}
        self.e = Engine(self.db)
        self.addCleanup(self.e.close)
        self.g = Governance(str(self.db) + ".governance.sqlite")

    def call(self, *args, source=None):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = admin.main(["--db", str(source or self.db), *map(str,args)])
        return code, json.loads(out.getvalue() or err.getvalue())

    def test_rehearsal_through_app_then_cli_restores_pair_with_tombstone(self):
        for scope in (self.scope, self.other):
            self.e.ask("Add document relay: Our duty number is 3180.", **scope)
            self.e.ask("Remember my region is Bristol", **scope)
            proposal = self.e.ask("Dry run set CRM account acme stage pilot", **scope)["answer"].split()[-1]
            self.e.ask("Approve proposal " + proposal, **scope)
            self.e.ask("Run next approved job", **scope)
            self.assertTrue(self.e.control.account(*scope.values(), "acme"))
            self.assertEqual(len(self.e.library.snapshot(*scope.values())["documents"]), 1)
        code, backup = self.call("backup", "--to", self.snapshot)
        self.assertEqual(code, 0, backup)
        code, attest = self.call("audit", "--snapshot", self.snapshot, "--expected-sha256", backup["sha256"])
        self.assertEqual(code, 0, attest)
        self.assertTrue(attest["matches_external_digest"])
        code, _ = self.call("retire", "--quiesced", "--tenant","synthetic", "--app","ops", "--user","retired")
        self.assertEqual(code, 0)
        self.assertFalse(self.g.allow_request(**self.scope, limit=60, window_seconds=60))
        code, restore = self.call("restore","--quiesced", "--snapshot", self.snapshot, "--to", self.target)
        self.assertEqual(code, 0, restore)
        self.assertEqual(restore["retirements_replayed"], 1)
        recovered = Engine(self.target)
        self.addCleanup(recovered.close)
        restored_ledger = Governance(str(self.target) + ".governance.sqlite")
        self.assertFalse(restored_ledger.allow_request(**self.scope, limit=60, window_seconds=60))
        self.assertTrue(restored_ledger.allow_request(**self.other, limit=60, window_seconds=60))
        self.assertIsNone(recovered.control.account(*self.scope.values(), "acme"))
        self.assertEqual(recovered.library.snapshot(*self.scope.values())["documents"],[])
        self.assertEqual(recovered.control.account(*self.other.values(), "acme")["stage"],"pilot")
        self.assertEqual(len(recovered.library.snapshot(*self.other.values())["documents"]),1)
        code, report = self.call("audit", source=self.target)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["tables_with_retired_rows"], [])
        self.assertEqual(len(report["subject_tables_checked"]),11)

    def test_quiescence_and_active_writer_required(self):
        args = ("retire", "--tenant","t", "--app","a", "--user","u")
        code, report = self.call(*args)
        self.assertEqual(code, 1)
        self.assertIn("quiesced",report["error"])
        with sqlite3.connect(self.db) as writer:
            writer.execute("BEGIN IMMEDIATE")
            code, report = self.call(*args,"--quiesced")
            self.assertEqual(code, 1)
            self.assertIn("busy", report["error"])
        self.assertTrue(self.g.allow_request("t","a","u",limit=1,window_seconds=60))

    def test_tamper_and_destination_protection(self):
        code, trusted = self.call("backup", "--to", self.snapshot)
        self.assertEqual(code, 0)
        self.target.write_bytes(b"keep")
        code, result = self.call("restore", "--quiesced","--snapshot",self.snapshot,"--to",self.target)
        self.assertEqual(code, 1)
        self.assertEqual(self.target.read_bytes(), b"keep")
        with self.snapshot.open("ab") as stream:
            stream.write(b"a mutation")
        code, result = self.call("audit","--snapshot",self.snapshot,"--expected-sha256",trusted["sha256"])
        self.assertEqual(code, 1)
        self.assertFalse(result["snapshot_registered"])
        self.assertFalse(result["matches_external_digest"])
        code, result = self.call("restore","--quiesced","--snapshot",self.snapshot,"--to",self.root/"new")
        self.assertEqual(code, 1)
        self.assertFalse((self.root/"new").exists())

    def test_audit_finds_out_of_band_reinsertion_and_omits_content(self):
        self.g.erase_subject(self.e.store,*self.scope.values())
        self.e.store.put_memory(*self.scope.values(),"k","private synthetic sentinel")
        code, report = self.call("audit")
        self.assertEqual(code, 1)
        self.assertEqual(report["tables_with_retired_rows"], ["memory"])
        self.assertNotIn("private synthetic sentinel", json.dumps(report))
        self.assertNotIn("synthetic",json.dumps(report))

    def test_lost_data_can_be_recovered_from_trusted_ledger_and_snapshot(self):
        self.call("backup", "--to", self.snapshot)
        self.e.close()
        self.db.unlink()
        code, report = self.call("restore","--quiesced","--snapshot",self.snapshot,"--to",self.target)
        self.assertEqual(code, 0,report)
        self.assertFalse(self.db.exists())

    def test_empty_ledger_never_silently_reinitializes_authority(self):
        Path(str(self.db) + ".governance.sqlite").write_bytes(b"")
        code, report = self.call("backup", "--to", self.snapshot)
        self.assertEqual(code, 1)
        self.assertIn("incomplete", report["error"])
        self.assertFalse(self.snapshot.exists())
