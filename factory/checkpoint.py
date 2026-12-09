"""Single-writer Modal Volume checkpoints for the small SQLite demonstration.

The volume stores one generation-tagged bundle. The live application operates in
private local scratch. Only one container/process may own the volume, including
during deployments. A head comparison diagnoses stale writers; it cannot fence
overlapping writers because Volumes do not expose a compare-and-swap operation.
This is a persistence option, not high availability or a disaster-recovery backup.
Volume storage and reload/commit time may be billable.
"""
import asyncio
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import tempfile


FILE = "factory-state.v1"
MAX_BYTES = 8 << 20
_MAGIC = b"FACTDB01"
_HEADER = struct.Struct(">8s16sII")
_DIGEST_SIZE = 32
_NAMES = ("factory.sqlite", "factory.sqlite.governance.sqlite")


def _read_bundle(mount):
    path = mount / FILE
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        if not mount.is_dir() or any(mount.glob(".factory-state-*.tmp")):
            raise ValueError("Missing mount or incomplete first publish")
        return None, ()
    if len(data) > MAX_BYTES or len(data) < _HEADER.size + _DIGEST_SIZE:
        raise ValueError("Invalid state bundle size")
    payload, checksum = data[:-_DIGEST_SIZE], data[-_DIGEST_SIZE:]
    if sha256(payload).digest() != checksum:
        raise ValueError("Invalid state checksum")
    magic, _, first, second = _HEADER.unpack_from(payload)
    if magic != _MAGIC or min(first, second) < 100 or _HEADER.size + first + second != len(payload):
        raise ValueError("Invalid state bundle header")
    split = _HEADER.size + first
    return checksum, (payload[_HEADER.size:split], payload[split:])


def _check_database(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid checkpoint database")


def _restore(mount, private):
    generation, items = _read_bundle(mount)
    for name, data in zip(_NAMES, items):
        if not data.startswith(b"SQLite format 3\0"):
            raise ValueError("Invalid SQLite header")
        path = private / name
        with path.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
        _check_database(path)
    return generation


def _bundle(private):
    pieces = []
    remaining = MAX_BYTES - _HEADER.size - _DIGEST_SIZE
    for name in _NAMES:
        path = private / name
        if not path.is_file():
            raise ValueError("Missing application database")
        with tempfile.TemporaryDirectory(dir=private) as snapshot:
            output = Path(snapshot) / name
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
                logical_size = source.execute("PRAGMA page_count").fetchone()[0] * source.execute(
                    "PRAGMA page_size"
                ).fetchone()[0]
                if logical_size > remaining:
                    raise ValueError("Checkpoint exceeds size limit")
                with closing(sqlite3.connect(output)) as target:
                    source.backup(target)
            size = output.stat().st_size
            if size > remaining:
                raise ValueError("Checkpoint exceeds size limit")
            pieces.append(output.read_bytes())
            remaining -= size
    header = _HEADER.pack(_MAGIC, secrets.token_bytes(16), *map(len, pieces))
    payload = header + b"".join(pieces)
    return payload + sha256(payload).digest()


def _publish(mount, content, expected_generation):
    generation, _ = _read_bundle(mount)
    if generation != expected_generation:
        raise ValueError("Volume generation changed")
    fd, filename = tempfile.mkstemp(prefix=".factory-state-", suffix=".tmp", dir=mount)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, mount / FILE)
    finally:
        Path(filename).unlink(missing_ok=True)


async def _volume_call(method):
    if hasattr(method, "aio"):
        await method.aio()
    else:  # Blocking fake or client exposing a synchronous method.
        await asyncio.to_thread(method)


async def _unavailable(send):
    await send({"type": "http.response.start", "status": 503, "headers": [
        (b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": b'{"error":"Persistent state unavailable."}'})


def checkpointed_asgi(make_application, folder, volume):
    """Wrap make_application(db_path) using an existing, exclusively owned volume.

    All mutating HTTP responses are bounded and buffered. A success is returned
    only after an explicit volume commit. An ambiguous outcome poisons this
    process until restart; callers can check receipts after an interrupted reply.
    """
    mount = Path(folder)
    lock = asyncio.Lock()
    scratch = inner = generation = None
    failed = False

    def discard():
        nonlocal scratch, inner, generation
        inner = generation = None
        if scratch is not None:
            scratch.cleanup()
            scratch = None

    async def initialize():
        nonlocal scratch, inner, generation
        if inner is None:
            scratch = tempfile.TemporaryDirectory(prefix="factory-private-")
            private = Path(scratch.name)
            await _volume_call(volume.reload)
            generation = await asyncio.to_thread(_restore, mount, private)
            inner = make_application(str(private / _NAMES[0]))

    async def app(scope, receive, send):
        nonlocal failed, generation
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.startup":
                    async with lock:
                        try:
                            if failed:
                                raise RuntimeError("Unavailable")
                            await initialize()
                        except Exception:
                            failed = True
                            await send({"type":"lifespan.startup.failed", "message":"Persistent state unavailable."})
                            return
                    await send({"type":"lifespan.startup.complete"})
                elif event["type"] == "lifespan.shutdown":
                    async with lock:
                        discard()
                    await send({"type":"lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        async with lock:
            if failed:
                await _unavailable(send)
                return
            events = []
            size = 0

            async def capture(event):
                nonlocal size
                size += len(event.get("body", b""))
                if size > 1 << 20 or len(events) >= 64:
                    raise ValueError("Response exceeds checkpoint buffering limit")
                events.append(event)

            try:
                await initialize()
                await inner(scope, receive, capture)
                if not events:  # Disconnected request; drop any private partial state.
                    discard()
                    return
                if events[0]["type"] != "http.response.start" or events[-1]["type"] != "http.response.body":
                    raise ValueError("Incomplete response")
                mutating = scope["method"] not in ("GET", "HEAD", "OPTIONS")
                if mutating:
                    if 200 <= events[0]["status"] < 300:
                        content = await asyncio.to_thread(_bundle, Path(scratch.name))
                        await _volume_call(volume.reload)
                        await asyncio.to_thread(_publish, mount, content, generation)
                        await _volume_call(volume.commit)
                        await _volume_call(volume.reload)
                        committed, _ = await asyncio.to_thread(_read_bundle, mount)
                        if committed != content[-_DIGEST_SIZE:]:
                            raise ValueError("Committed generation could not be verified")
                        generation = committed
                    else:
                        # Includes endpoint exceptions translated into 500 responses.
                        discard()
            except asyncio.CancelledError:
                failed = True
                raise
            except Exception:
                failed = True
                await _unavailable(send)
                return
            for event in events:
                await send(event)

    return app
