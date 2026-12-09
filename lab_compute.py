"""Offline serving reference. All model weights are explicit, hand-authored fixture weights.

The model has one causal attention head and no external checkpoint or dependencies.
The local process transport and its serialized KV state are restricted to trusted
workers. Regional residency, GPU execution and provider billing require separate
infrastructure. Run "python lab_compute.py generate query evidence" to try it.
"""
from collections import deque
from dataclasses import dataclass
import json
import math
import select
import subprocess
import sys
from threading import Lock
import time


VOCAB = ("query", "evidence", "check", "reply")
VERSION = "relay-attention-v1"
# Row i holds the query, key and value projections of the i-th one-hot token.
QUERY = ((2, 0), (0, 2), (-2, 0), (0, -2))
KEY = ((1, 0), (0, 1), (-1, 0), (0, -1))
VALUE = ((1, 0), (0, 1), (-1, 0), (0, -1))
READOUT = ((0, -1), (1, 0), (0, 1), (-1, 0))
CONTEXT = 64


@dataclass
class AttentionState:
    keys: list
    values: list
    last: str

    def wire(self):
        return dict(version=VERSION, keys=self.keys, values=self.values, last=self.last)

    @classmethod
    def restore(cls, wire):
        if wire["version"] != VERSION or wire["last"] not in VOCAB:
            raise ValueError("incompatible model state")
        if not 1 <= len(wire["keys"]) == len(wire["values"]) <= CONTEXT:
            raise ValueError("invalid cache length")
        for row in wire["keys"] + wire["values"]:
            if len(row) != 2 or not all(type(x) in (float, int) and math.isfinite(x) for x in row):
                raise ValueError("invalid cache row")
        return cls(list(wire["keys"]), list(wire["values"]), wire["last"])


def append(state, token):
    if len(state.keys) >= CONTEXT:
        raise ValueError("context limit")
    if token not in VOCAB:
        raise ValueError("unknown token")
    i = VOCAB.index(token)
    state.keys.append(KEY[i])
    state.values.append(VALUE[i])
    state.last = token


def prefill(prompt):
    if not isinstance(prompt, (list, tuple)) or not 1 <= len(prompt) <= CONTEXT:
        raise ValueError("invalid prompt length")
    state = AttentionState([], [], "")
    for token in prompt:
        append(state, token)
    return state


def next_token(state):
    q = QUERY[VOCAB.index(state.last)]
    scores = [(q[0]*k[0] + q[1]*k[1])/math.sqrt(2) for k in state.keys]
    peak = max(scores)
    masses = [math.exp(s - peak) for s in scores]
    total = sum(masses)
    vector = [sum(m*v[d] for m,v in zip(masses,state.values))/total for d in (0,1)]
    logits = [round(vector[0]*w[0] + vector[1]*w[1], 12) for w in READOUT]
    return VOCAB[max(range(len(logits)), key=logits.__getitem__)]


def decode(state, count):
    if type(count) is not int or not 0 <= count <= CONTEXT - len(state.keys):
        raise ValueError("generation exceeds remaining context")
    output = []
    for _ in range(count):
        output.append(next_token(state))
        append(state, output[-1])
    return output


def generate(prompt, count, reuse=True):
    state = prefill(prompt)
    if type(count) is not int or not 0 <= count <= CONTEXT - len(prompt):
        raise ValueError("generation exceeds remaining context")
    if reuse:
        return decode(state, count), len(prompt) + count
    output = []
    projected = len(prompt)
    for i in range(count):
        if i:
            state = prefill(list(prompt) + output)
            projected += len(state.keys)
        output.append(next_token(state))
    return output, projected


def verify_draft(prompt, proposals):
    """Verify a draft block, correcting its first mismatch. Caller can redraft thereafter."""
    state = prefill(prompt)
    if not isinstance(proposals, (tuple, list)) or len(proposals) > CONTEXT - len(prompt):
        raise ValueError("draft exceeds remaining context")
    actual = []
    accepted = 0
    for proposal in proposals:
        if proposal not in VOCAB:
            raise ValueError("unknown draft token")
        predicted = next_token(state)
        actual.append(predicted)
        append(state, predicted)
        if proposal != predicted:
            break
        accepted += 1
    return {"tokens": actual, "accepted": accepted}


class FairQueue:
    """Bound outstanding queued items per tenant and dispatch active tenants round-robin."""
    def __init__(self, capacity, per_tenant):
        if capacity < 1 or per_tenant < 1:
            raise ValueError("positive capacities required")
        self.capacity = capacity
        self.per_tenant = per_tenant
        self.queues = {}
        self.turns = deque()
        self.size = 0
        self.lock = Lock()

    def offer(self, tenant, item):
        with self.lock:
            queue = self.queues.get(tenant)
            if self.size >= self.capacity or (queue is not None and len(queue) >= self.per_tenant):
                return False
            if queue is None:
                queue = self.queues[tenant] = deque()
                self.turns.append(tenant)
            queue.append(item)
            self.size += 1
            return True

    def take(self):
        with self.lock:
            if not self.turns:
                return None
            tenant = self.turns.popleft()
            queue = self.queues[tenant]
            item = queue.popleft()
            self.size -= 1
            if queue:
                self.turns.append(tenant)
            else:
                del self.queues[tenant]
            return tenant, item


def placement(work, worker_count):
    """Greedy longest-first placement. Work is measured or estimated positive token cost."""
    if type(worker_count) is not int or worker_count < 1 or any(type(n) is not int or n < 1 for n in work):
        raise ValueError("positive worker count and work estimates required")
    loads = [0] * worker_count
    assignments = [None] * len(work)
    for index in sorted(range(len(work)), key=lambda i: -work[i]):
        worker = min(range(worker_count), key=loads.__getitem__)
        assignments[index] = worker
        loads[worker] += work[index]
    return assignments, loads


def accelerator_available():
    """Check the optional CuPy/CUDA installation on this machine."""
    try:
        import cupy
        return cupy.cuda.runtime.getDeviceCount() > 0
    except (ImportError, OSError, RuntimeError):
        return False


def select_backend(preferred, fallback, available=None):
    if preferred == "cpu":
        return "cpu"
    if preferred != "accelerator":
        raise ValueError("unknown backend")
    if available is None:
        available = accelerator_available()
    if available:
        return "accelerator"
    if fallback:
        return "cpu"
    raise ValueError("requested accelerator is unavailable")


def array_generate(prompt, count, xp):
    """Evaluate the same weight matrices with a NumPy-compatible CPU/GPU runtime."""
    state = prefill(prompt)
    if type(count) is not int or not 0 <= count <= CONTEXT - len(state.keys):
        raise ValueError("generation exceeds remaining context")
    query, key, value, output = (xp.asarray(w, dtype=xp.float64)
                                 for w in (QUERY, KEY, VALUE, READOUT))
    keys, values = (xp.empty((CONTEXT, 2), dtype=xp.float64) for _ in range(2))
    ids = xp.asarray([VOCAB.index(t) for t in prompt])
    length = len(prompt)
    keys[:length], values[:length] = key[ids], value[ids]
    last = VOCAB.index(prompt[-1])
    result = []
    for _ in range(count):
        scores = (keys[:length] @ query[last]) / math.sqrt(2)
        masses = xp.exp(scores - scores.max())
        vector = (masses @ values[:length]) / masses.sum()
        # Canonicalize near-ties before the stable argmax on both backends.
        last = int(xp.argmax(xp.round(output @ vector, 12)).item())
        keys[length], values[length] = key[last], value[last]
        length += 1
        result.append(VOCAB[last])
    return result


def run_backend(prompt, count, preferred="cpu", fallback=False):
    backend = select_backend(preferred, fallback)
    if backend == "accelerator":
        import cupy
        return array_generate(prompt, count, cupy)
    return generate(prompt, count)[0]


def serve_request(request):
    op = request["op"]
    if op == "generate":
        return run_backend(request["prompt"], request["count"], request.get("backend", "cpu"),
                           request.get("fallback", False))
    if op == "prefill":
        return prefill(request["prompt"]).wire()
    if op == "decode":
        return decode(AttentionState.restore(request["state"]), request["count"])
    raise ValueError("unknown operation")


class Cell:
    """Local on-demand CPU process with explicit idle reclamation."""
    def __init__(self, name, allowed, clock=time.monotonic):
        self.name, self.allowed, self.clock = name, frozenset(allowed), clock
        self.process = None
        self.last_used = None
        self.starts = 0
        self.healthy = True
        self.lock = Lock()

    def _stop(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            finally:
                self.process.stdout.close()
                self.process = None

    def stop(self):
        with self.lock:
            self._stop()

    def reclaim(self, idle_seconds):
        if idle_seconds < 0:
            raise ValueError("idle period cannot be negative")
        with self.lock:
            if self.process is not None and self.clock() - self.last_used >= idle_seconds:
                self._stop()
                return True
            return False

    def call(self, tenant, request):
        if tenant not in self.allowed:
            raise PermissionError("tenant not eligible")
        with self.lock:
            if not self.healthy:
                raise ConnectionError("cell unavailable")
            if self.process is None:
                self.process = subprocess.Popen([sys.executable, __file__, "worker"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                self.starts += 1
            try:
                self.process.stdin.write(json.dumps(request, allow_nan=False)+"\n")
                self.process.stdin.flush()
                if not select.select([self.process.stdout], [], [], 10)[0]:
                    self.process.kill()
                    raise ConnectionError("worker deadline exceeded")
                line = self.process.stdout.readline()
                if not line:
                    raise ConnectionError("worker exited")
                result = json.loads(line)
            except (ConnectionError, OSError) as exc:
                self.healthy = False
                self._stop()
                raise ConnectionError("worker transport failed") from exc
            self.last_used = self.clock()
            if "error" in result:
                raise ValueError(result["error"])
            return result["value"]


class Router:
    """Only replay pure inference. Select among permitted, healthy cells in preference order."""
    def __init__(self, cells):
        self.cells = cells

    def call(self, tenant, request):
        permitted = [cell for cell in self.cells if tenant in cell.allowed]
        if not permitted:
            raise PermissionError("no authorized cell")
        for cell in permitted:
            try:
                return cell.name, cell.call(tenant, request)
            except ConnectionError:
                continue
        raise ConnectionError("no healthy authorized cell")


def account(seconds, accepted, *, watts, pue, grid_g_kwh, usd_hour):
    """Convert measured or stipulated wall time with explicit, scenario-only coefficients."""
    if any(not math.isfinite(x) or x < 0 for x in (seconds, watts, grid_g_kwh, usd_hour, pue)):
        raise ValueError("finite nonnegative inputs required")
    if pue < 1 or type(accepted) is not int or accepted < 0:
        raise ValueError("invalid PUE or accepted count")
    kwh = seconds / 3600 * watts / 1000 * pue
    grams = kwh * grid_g_kwh
    cost = seconds / 3600 * usd_hour
    return dict(kwh=kwh, grams_co2e=grams, usd=cost,
                grams_per_accepted=grams/accepted if accepted else None)


if __name__ == "__main__":
    if sys.argv[1:] == ["worker"]:
        for line in sys.stdin:
            try:
                value = {"value": serve_request(json.loads(line))}
            except (TypeError, ValueError, KeyError) as exc:
                value = {"error": str(exc)}
            print(json.dumps(value), flush=True)
    elif sys.argv[1:2] in (["generate"], ["accelerate"]):
        backend = "accelerator" if sys.argv[1] == "accelerate" else "cpu"
        print(json.dumps(run_backend(sys.argv[2:], 4, backend)))
    else:
        raise SystemExit("Usage: python lab_compute.py generate|accelerate <tokens>")
