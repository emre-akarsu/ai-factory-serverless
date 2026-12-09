from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from connector_worker import Worker
from factory.control import Control
from factory.governance import Governance


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "working.sqlite"
        self.scope = ("tenant-a", "support", "caseworker")
        self.now = 100
        self.worker = self.open()
        self.secret = secrets.token_urlsafe(32)
        self.env = patch.dict(os.environ, {"FACTORY_CRM_PREVIEW_SECRET": self.secret,
                      "FACTORY_CRM_PREVIEW_ACCEPT_SHA256": sha256(self.secret.encode()).hexdigest()})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.grant = self.worker.grant("northstar", 60)

    def open(self, scope=None):
        return Worker(self.db, scope or self.scope, clock=lambda: self.now)

    def put(self, event="demo", due=100):
        return self.worker.enqueue(event, self.grant, "northstar", "pilot", due)

    def test_timer_restart_duplicate_and_no_automatic_crm_commit(self):
        self.assertEqual(self.put(due=110), "queued")
        self.assertEqual(self.put(due=110), "duplicate")
        with self.assertRaises(ValueError):
            self.put(due=111)
        self.assertEqual(self.open().drain(), [])
        self.now = 110
        worker = self.open()
        outcome = worker.drain()[0]
        self.assertEqual(outcome["status"], "previewed")
        api = Control(worker.store)
        self.assertIsNone(api.account(*self.scope,"northstar"))
        self.assertEqual(api.run_next(*self.scope)["status"], "empty")
        self.assertTrue(api.approve(*self.scope, outcome["proposal"])["ok"])
        self.assertEqual(api.run_next(*self.scope)["status"], "done")
        self.assertEqual(worker.drain(), [])

    def test_changed_credentials_retry_without_leaking_material(self):
        self.put()
        new = secrets.token_urlsafe(32)
        os.environ["FACTORY_CRM_PREVIEW_SECRET"] = new
        outcomes = [self.worker.drain()]
        self.assertEqual(outcomes[0][0]["status"], "credential_unavailable")
        os.environ["FACTORY_CRM_PREVIEW_ACCEPT_SHA256"] = sha256(new.encode()).hexdigest()
        outcomes.append(self.worker.drain())
        self.assertEqual(outcomes[-1][0]["status"], "previewed")
        for raw in (self.secret, new):
            self.assertNotIn(raw, json.dumps(outcomes))
            self.assertNotIn(raw.encode(), self.db.read_bytes())

    def test_revoke_expire_and_target_scope(self):
        self.put()
        self.worker.revoke(self.grant)
        self.assertEqual(self.worker.drain()[0]["status"], "denied")
        self.grant = self.worker.grant("northstar", 5)
        self.put("expiry", 105)
        self.now = 105
        self.assertEqual(self.worker.drain()[0]["status"], "denied")
        self.grant = self.worker.grant("northstar", 40)
        with self.assertRaises(PermissionError):
            self.worker.enqueue("bad", self.grant, "other", "pilot", 100)
        other = self.open(("tenant-b", "support", "caseworker"))
        with self.assertRaises(PermissionError):
            other.enqueue("bad", self.grant, "northstar", "pilot", 100)
        self.assertFalse(other.revoke(self.grant))
        with self.assertRaises(ValueError):
            self.worker.grant("northstar", 10, reference="USER_CONTROLLED_SECRET")
        with self.assertRaises(ValueError):
            self.worker.grant("northstar", 10, audience="remote-crm")
        self.assertEqual(other.drain(), [])

    def test_concurrent_workers_atomic_rollback_and_reattempt(self):
        self.put()
        with self.worker.store._transaction() as db:
            db.execute("CREATE TRIGGER fail_ack BEFORE UPDATE ON connector_events BEGIN "
                       "SELECT RAISE(ABORT,'injected fault'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.worker.drain()
        with self.worker.store._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM factory_proposals").fetchone()[0],0)
            db.execute("DROP TRIGGER fail_ack")
        workers=[self.open(), self.open()]
        with ThreadPoolExecutor(max_workers=2) as threads:
            outcomes=list(threads.map(lambda w:w.drain(), workers))
        self.assertEqual(sum(len(result) for result in outcomes),1)

    def test_portable_export_preserves_pending_event_and_scoped_grant(self):
        import dataops
        self.put("exported", 105)
        archive=self.db.with_suffix(".json")
        digest=dataops.export(self.db,archive)
        database=dataops.restore(archive,self.db.parent/"portable",digest)
        imported=Worker(database,self.scope,clock=lambda:105)
        self.assertEqual(imported.drain()[0]["status"],"previewed")
        self.assertEqual(imported.drain(),[])
        self.assertNotIn(self.secret,archive.read_text())
        imported.store.forget(*self.scope)
        with imported.store._transaction() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM connector_grants").fetchone()[0],0)

    def test_missing_rights_ledger_fails_closed_before_drain(self):
        self.put()
        self.worker.rights.rename(self.worker.rights.with_suffix(".saved"))
        with self.assertRaisesRegex(ValueError,"existing governance ledger"):
            self.open()
        with self.assertRaisesRegex(ValueError,"existing governance ledger"):
            self.worker.drain()
        self.assertFalse(self.worker.rights.exists())

    def test_reset_retirement_and_restore_drop_pending_work(self):
        self.put()
        gov=Governance(self.worker.rights)
        snapshot=self.db.with_suffix(".backup")
        gov.backup(self.db, snapshot)
        self.worker.store.forget(*self.scope)
        self.assertEqual(self.worker.drain(),[])
        with self.worker.store._transaction() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM connector_grants").fetchone()[0],0)
        self.grant=self.worker.grant("northstar", 10)
        self.put("again")
        gov.erase_subject(self.worker.store,*self.scope)
        with self.assertRaises(PermissionError):
            self.worker.drain()
        with self.assertRaises(PermissionError):
            self.worker.grant("northstar",5)
        target=self.db.with_suffix(".restored")
        gov.restore(snapshot,target)
        with closing(sqlite3.connect(target)) as conn:
            for table in ("connector_grants","connector_events"):
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],0)
