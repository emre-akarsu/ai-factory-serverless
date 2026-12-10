"""Optional timing hooks at capability boundaries. Normal benchmark output is unchanged."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter_ns, process_time_ns


_active = ContextVar("component_profile", default=None)


class Meter:
    def __init__(self):
        self.windows = {}
        self.tokens = {}
        self.start = perf_counter_ns(), process_time_ns()

    def complete(self, capability):
        wall, cpu = perf_counter_ns(), process_time_ns()
        if capability in self.windows:
            raise ValueError(f"Repeated timing boundary for capability {capability}")
        self.windows[capability] = ((wall - self.start[0]) / 1e6, (cpu - self.start[1]) / 1e6)
        self.start = wall, cpu


@contextmanager
def recording():
    meter = Meter()
    token = _active.set(meter)
    try:
        yield meter
    finally:
        _active.reset(token)


def finish_panel(identifier):
    meter = _active.get()
    if meter is not None:
        meter.complete(identifier)


def record_local_tokens(identifier, label, input_count, output_count):
    meter = _active.get()
    if meter is not None:
        meter.tokens.setdefault(identifier, []).append({
            "label": label, "input": input_count, "output": output_count,
            "scope": "Enumerated fixture vocabulary tokens, on these successful calls only.",
        })
