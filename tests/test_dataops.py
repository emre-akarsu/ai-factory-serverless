from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import dataops
from dataops import document_slug, export, governance_path, initialize, migrate, restore, sync
from factory.control import Control
from factory.governance import Governance


S = ("tenant","app","operator")


def up(seq=1, text="Approved handbook", key="42"):
    return {"seq":seq,"op":"upsert","id":key,"text":text}


def rm(seq=2, key="42"):
    return {"seq":seq,"op":"delete","id":key}


class DataOpsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/"app.sqlite"
        self.store,self.lib = initialize(self.path)

    def test_additive_versioning_and_old_writer_after_expansion(self):
        self.assertEqual(migrate(self.store,1), 1)
        with self.store._transaction() as c:
            c.execute("INSERT INTO dataops_streams(tenant,app,subject,stream,cursor) VALUES(?,?,?,?,?)",(*S,"v1",7))
        self.assertEqual(migrate(self.store), 2)
        self.assertEqual(migrate(self.store), 2)
        with self.store._transaction() as c:
            c.execute("INSERT INTO dataops_streams(tenant,app,subject,stream,cursor) VALUES(?,?,?,?,?)",(*S,"old",8))
            self.assertEqual(c.execute("SELECT last_event_hash FROM dataops_streams ORDER BY stream").fetchall(),[("",),("",)])
        self.store.put_memory(*S,"region","York")
        self.assertEqual(self.store.get_memory(*S,"region"),"York")

    def test_failed_ddl_rolls_back_pending_expansions_and_history(self):
        migrate(self.store,1)
        bad = (*dataops.MIGRATIONS[:1], ("ALTER TABLE dataops_streams ADD COLUMN extra INT",
                                        "INSERT INTO missing_table VALUES(7)"))
        with patch.object(dataops,"MIGRATIONS",bad), self.assertRaises(sqlite3.OperationalError):
            migrate(self.store)
        with self.store._transaction() as c:
            self.assertEqual(c.execute("SELECT max(version) FROM dataops_history").fetchone()[0], 1)
            self.assertNotIn("extra",[row[1] for row in c.execute("PRAGMA table_info(dataops_streams)")])
        self.assertEqual(migrate(self.store), 2)

    def test_tampered_migration_history_or_unknown_version_is_rejected(self):
        migrate(self.store)
        with self.store._transaction() as c:
            c.execute("UPDATE dataops_history SET digest='drift' WHERE version=1")
        with self.assertRaises(ValueError):
            migrate(self.store)

    def test_replay_and_deletion_clear_graph_cache_and_cursor_on_forget(self):
        batch = [up(),up(2,"Owner is Rita","77")]
        self.assertEqual(sync(self.path,*S,"desk",batch),{"cursor":2,"applied":2})
        self.assertEqual(sync(self.path,*S,"desk",batch),{"cursor":2,"applied":0})
        with self.assertRaisesRegex(ValueError,"changed event"):
            sync(self.path,*S,"desk",[up(2,"different","77")])
        first,second = (document_slug("desk",key) for key in ("42","77"))
        self.lib.invoke(*S,f"Link documents {first} owner {second}")
        self.store.put_cache(*S,"answer",True,100)
        self.assertEqual(sync(self.path,*S,"desk",[rm(3)]),{"cursor":3,"applied":1})
        snapshot = self.lib.snapshot(*S)
        self.assertEqual([d["id"] for d in snapshot["documents"]],["private:"+second])
        self.assertEqual(snapshot["edges"],[])
        self.assertIsNone(self.store.get_cache(*S,"answer"))
        self.store.forget(*S)
        self.assertEqual(sync(self.path,*S,"desk",[]),{"cursor":0,"applied":0})

    def test_collision_rolls_back_earlier_event_and_cursor(self):
        sync(self.path,*S,"desk",[up()])
        slug = document_slug("desk","other")
        self.lib.invoke(*S,f"Add document {slug}: Locally authored")
        with self.assertRaisesRegex(ValueError,"conflicts"):
            sync(self.path,*S,"desk",[up(2,"intermediate"),up(3,"overwrite","other")])
        self.assertEqual(sync(self.path,*S,"desk",[])["cursor"],1)
        self.assertCountEqual([r["text"] for r in self.lib.snapshot(*S)["documents"]],
                              ["Locally authored","Approved handbook"])
        with self.assertRaisesRegex(ValueError,"gap"):
            sync(self.path,*S,"desk",[rm(4)])

    def test_cross_scope_isolation_and_retired_scope_cannot_sync(self):
        other = ("other",S[1],S[2])
        for scope,text in ((S,"Private A"),(other,"Private B")):
            sync(self.path,*scope,"desk",[up(1,text)])
        Governance(governance_path(self.path)).erase_subject(self.store,*S)
        with self.assertRaisesRegex(ValueError,"retired"):
            sync(self.path,*S,"desk",[up()])
        self.assertEqual(self.lib.snapshot(*S)["documents"],[])
        self.assertEqual(self.lib.snapshot(*other)["documents"][0]["text"],"Private B")

    def test_round_trip_is_canonical_and_serves_receipts_memory_and_sync(self):
        self.store.put_memory(*S,"region","York")
        control = Control(self.store)
        obj = control.put_object(*S,b"\xff\x00")
        p = control.propose(*S,"tandem","pilot")["proposal"]
        control.approve(*S,p)
        control.run_next(*S)
        sync(self.path,*S,"desk",[up()])
        gate=Governance(governance_path(self.path))
        gate.record_evaluation("r1","suite",{"cases":1,"correct":1,"unsafe":0,"work_units":1})
        arc=self.path.parent/"exit.json"
        expected=export(self.path,arc)
        db=restore(arc,self.path.parent/"target",expected)
        store,library=initialize(db)
        self.assertEqual(store.get_memory(*S,"region"),"York")
        self.assertEqual(Control(store).receipt(*S,p)["stage"],"pilot")
        self.assertEqual(Control(store).get_object(*S,obj),b"\xff\x00")
        self.assertEqual(library.snapshot(*S)["documents"][0]["text"],"Approved handbook")
        self.assertEqual(sync(db,*S,"desk",[up()]),{"cursor":1,"applied":0})
        self.assertEqual(export(db,self.path.parent/"again.json"),expected)

    def test_exit_filters_pending_erasure_before_bytes_are_written(self):
        self.store.put_memory(*S,"region","unique_erased_value")
        with closing(sqlite3.connect(governance_path(self.path))) as conn,conn:
            conn.execute("INSERT INTO tombstones VALUES(?,?,?)",S)
        out=self.path.parent/"backup.json"
        digest=export(self.path,out)
        self.assertNotIn(b"unique_erased_value",out.read_bytes())
        restored=restore(out,self.path.parent/"restored",digest)
        self.assertFalse(Governance(governance_path(restored)).allow_request(*S,limit=1,window_seconds=60))

    def test_import_is_create_only_and_fails_closed_on_malformed_trusted_file(self):
        out=self.path.parent/"backup.json"
        checksum=export(self.path,out)
        with self.assertRaises(FileExistsError):
            export(self.path,out)
        target=self.path.parent/"restored"
        with self.assertRaises(ValueError):
            restore(out,target,"0"*64)
        data=json.loads(out.read_bytes())
        data["tables"]["main.memory"]["rows"]=[[None]*5]
        out.write_bytes(dataops.canonical(data))
        with self.assertRaises(sqlite3.IntegrityError):
            restore(out,target,dataops.digest(out.read_bytes()))
        self.assertFalse(target.exists())

    def test_unknown_source_table_refuses_partial_export(self):
        with self.store._transaction() as conn:
            conn.execute("CREATE TABLE future_entity(value TEXT)")
        with self.assertRaisesRegex(ValueError,"incomplete"):
            export(self.path,self.path.parent/"backup.json")
