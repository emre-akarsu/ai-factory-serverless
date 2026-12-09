import asyncio
from hashlib import sha256
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from factory import checkpoint
from factory.checkpoint import checkpointed_asgi
from factory.web import make_asgi


from benchmarks.checkpoint_cases import FakeVolume, request, shutdown


class CheckpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.backend = {}

    def instance(self, name):
        path = Path(self.folder.name) / name
        path.mkdir()
        volume = FakeVolume(path, self.backend)
        application = checkpointed_asgi(lambda db: make_asgi(db, "0123456789abcdef"), path, volume)
        self.addAsyncCleanup(shutdown, application)
        return application, volume

    async def test_commit_precedes_success_and_reopen_restores_both_databases(self):
        app, volume = self.instance("first")
        # Prove the app and adjacent governance DB were captured in one generation.
        check = lambda: self.assertEqual(volume.commits, 1)
        self.assertEqual((await request(app, "Remember my region is York", on_send=check))[0], 200)
        other, _ = self.instance("second")
        self.assertIn("York", (await request(other, "What is my region?"))[1]["answer"])
        with tempfile.TemporaryDirectory() as scratch:
            private = Path(scratch)
            checkpoint._restore(Path(self.folder.name) / "second", private)
            with closing(sqlite3.connect(private / checkpoint._NAMES[1])) as conn:
                self.assertEqual(conn.execute("SELECT used FROM quota").fetchone()[0], 2)
        self.assertEqual(sorted(f.name for f in volume.mount.iterdir()), [checkpoint.FILE])

    async def test_commit_error_poison_and_cold_restart(self):
        first, vol = self.instance("first")
        await request(first, "Remember my region is York")
        vol.fail = True
        self.assertEqual((await request(first, "Remember my region is Lima"))[0], 503)
        vol.fail = False
        self.assertEqual((await request(first))[0], 503)
        second, _ = self.instance("second")
        self.assertIn("York", (await request(second, "What is my region?"))[1]["answer"])

    async def test_commit_error_after_durable_write_does_not_acknowledge_effect(self):
        first, vol = self.instance("ambiguous")
        original = vol.commit
        def uncertain():
            original()
            raise OSError("Transport lost acknowledgement")
        vol.commit = uncertain
        self.assertEqual((await request(first, "Remember my region is York"))[0], 503)
        self.assertEqual((await request(first))[0], 503)
        second, _ = self.instance("replacement")
        self.assertIn("York", (await request(second, "What is my region?"))[1]["answer"])

    async def test_acknowledged_but_dropped_commit_returns_503(self):
        first, vol = self.instance("first")
        vol.lose = True
        self.assertEqual((await request(first, "Remember my region is York"))[0], 503)

    async def test_corrupt_snapshot_and_truncated_snapshot_never_boot_empty(self):
        first, _ = self.instance("first")
        await request(first, "Remember my region is York")
        good = self.backend["head"]
        for i, content in enumerate((good[:-1], good[:100] + b"!" + good[101:], b"")):
            self.backend["head"] = content
            other, vol = self.instance(f"second-{i}")
            self.assertEqual((await request(other))[0], 503)
            self.assertEqual(vol.commits, 0)
            self.assertEqual(self.backend["head"], content)

    async def test_valid_checksum_with_invalid_database_fails_closed(self):
        first, _ = self.instance("first")
        await request(first, "Remember my region is York")
        body = bytearray(self.backend["head"][:-32])
        body[checkpoint._HEADER.size:checkpoint._HEADER.size+6] = b"broken"
        self.backend["head"] = bytes(body) + sha256(body).digest()
        other, vol = self.instance("second")
        self.assertEqual((await request(other))[0], 503)
        self.assertEqual(vol.commits, 0)

    async def test_observed_head_conflict_rejects_stale_writer(self):
        stale, stale_volume = self.instance("stale")
        self.assertEqual((await request(stale))[0], 200)
        winner, _ = self.instance("winner")
        await request(winner, "Remember my region is York")
        head = self.backend["head"]
        self.assertEqual((await request(stale,"Remember my region is Lima"))[0], 503)
        self.assertEqual(self.backend["head"], head)
        self.assertEqual(stale_volume.commits, 0)

    async def test_size_cap_and_rejected_requests_do_not_commit(self):
        app, volume = self.instance("safe")
        self.assertEqual((await request(app, "hello", token=b"invalid"))[0], 401)
        self.assertEqual((await request(app))[0], 200)
        self.assertEqual(volume.commits, 0)
        with patch.object(checkpoint, "MAX_BYTES", 64):
            self.assertEqual((await request(app, "Remember my region is York"))[0], 503)
        self.assertEqual(volume.commits, 0)

    async def test_concurrent_input_serialized_without_lost_commit(self):
        app, volume = self.instance("shared")
        results = await asyncio.gather(*(request(app, "What is my region?") for _ in range(3)))
        self.assertEqual([s for s,_ in results], [200,200,200])
        self.assertEqual(volume.commits, 3)
