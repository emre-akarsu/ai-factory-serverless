"""Local bounded conversation context and opt-in recall of completed events.

Scope is supplied by the authenticated caller. Both memory types live in the
existing Store memory table and participate in live forget and restore erasure.
"""
import json
import math
import time

from .store import _ident, _json, _scope


_PREFIX = "session-memory.v1."
_EPISODES = _PREFIX + "episodes"
_WHERE = "tenant=? AND app=? AND subject=?"
_MAX_EPISODES = 256


def _integer(value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"expected an integer between {lower} and {upper}")
    return value


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("expected a nonnegative finite time")
    return value


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > limit:
        raise ValueError(f"expected nonempty text up to {limit} UTF-8 bytes")
    return value


def _turn_key(conversation):
    return _ident(_PREFIX + "turns." + _text(conversation, 256))


def render_context(turns):
    """The exact plain-text context whose UTF-8 bytes the budget bounds."""
    return "\n".join(f"{turn['role']}: {turn['text']}" for turn in turns)


class SessionMemory:
    def __init__(self, store, *, clock=time.time, max_turns=16, ttl_seconds=900):
        self.store = store
        self.clock = clock
        self.max_turns = _integer(max_turns, 1, 256)
        self.ttl_seconds = _seconds(ttl_seconds)

    def _update(self, scope, key, change):
        scope = _scope(*scope)
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT value FROM memory WHERE {_WHERE} AND key=?", (*scope, key)).fetchone()
            old = json.loads(row[0]) if row else None
            new, answer = change(old)
            if new != old:
                if new is None:
                    conn.execute(f"DELETE FROM memory WHERE {_WHERE} AND key=?", (*scope, key))
                else:
                    conn.execute("INSERT INTO memory VALUES (?,?,?,?,?) "
                                 "ON CONFLICT(tenant,app,subject,key) DO UPDATE SET value=excluded.value",
                                 (*scope, key, _json(new)))
            return answer

    def _live_turns(self, turns, now):
        return [turn for turn in turns or [] if turn["expires"] > now][-self.max_turns:]

    def append_turn(self, scope, conversation, role, text):
        if role not in ("user", "assistant"):
            raise ValueError("role must be user or assistant")
        _text(text, 4096)

        def append(old):
            now = _seconds(self.clock())
            turns = self._live_turns(old, now)
            if self.ttl_seconds:
                turns.append({"role": role, "text": text, "expires": now + self.ttl_seconds})
            return turns[-self.max_turns:] or None, None

        self._update(scope, _turn_key(conversation), append)

    def working_context(self, scope, conversation, *, max_bytes=4096):
        _integer(max_bytes, 0, 1048576)

        key = _turn_key(conversation)
        old = self.store.get_memory(*scope, key) or []
        turns = self._live_turns(old, _seconds(self.clock()))
        if len(turns) != len(old):
            # A concurrent append may have arrived since the read. Prune the current
            # value under the write lock only when the snapshot actually needs it.
            def prune(current):
                live = self._live_turns(current, _seconds(self.clock()))
                return live or None, live
            turns = self._update(scope, key, prune)

        size = 0
        selected = []
        for row in reversed(turns):
            turn = {"role": row["role"], "text": row["text"]}
            width = len(render_context([turn]).encode("utf-8")) + bool(selected)
            if size + width > max_bytes:
                break
            selected.append(turn)
            size += width
        return list(reversed(selected))

    def set_consent(self, scope, enabled):
        if type(enabled) is not bool:
            raise ValueError("consent must be an explicit boolean")
        # Row absence means there is no consent. Revocation drops the whole journal.
        self._update(scope, _EPISODES, lambda old: ((old if old is not None else {}) if enabled else None, None))

    def complete(self, scope, event_id, topic, outcome, completed_at):
        _text(event_id, 128)
        record = {"id": event_id, "topic": _text(topic, 128), "outcome": _text(outcome, 4096),
                  "completed_at": _seconds(completed_at)}

        def insert(old):
            if old is None:
                raise PermissionError("episodic consent required")
            if completed_at > _seconds(self.clock()):
                raise ValueError("event must already be completed")
            if event_id in old:
                if old[event_id] != record:
                    raise ValueError("event id already exists with different content")
                return old, None
            if len(old) >= _MAX_EPISODES:
                raise ValueError("journal full; remove an event before writing")
            return {**old, event_id: record}, None

        self._update(scope, _EPISODES, insert)

    def recall(self, scope, *, topic=None, since=None, until=None, limit=8):
        _integer(limit, 0, _MAX_EPISODES)
        if topic is not None:
            _text(topic, 128)
        for boundary in (since, until):
            if boundary is not None:
                _seconds(boundary)
        if since is not None and until is not None and since > until:
            raise ValueError("time window reversed")
        journal = self.store.get_memory(*scope, _EPISODES) or {}
        rows = [r for r in journal.values() if (topic is None or topic == r["topic"])
                and (since is None or since <= r["completed_at"]) and (until is None or r["completed_at"] < until)]
        return sorted(rows, key=lambda r: (-r["completed_at"], r["id"]))[:limit]

    def correct(self, scope, event_id, outcome):
        _text(event_id, 128)
        _text(outcome, 4096)

        def amend(old):
            if old is None or event_id not in old:
                raise KeyError("unknown event")
            return {**old, event_id: {**old[event_id], "outcome": outcome}}, None

        self._update(scope, _EPISODES, amend)

    def delete(self, scope, event_id):
        _text(event_id, 128)

        def remove(old):
            if old is None or event_id not in old:
                return old, False
            return {k: v for k, v in old.items() if k != event_id}, True

        return self._update(scope, _EPISODES, remove)

    def forget(self, scope):
        params = _scope(*scope)
        with self.store._transaction() as conn:
            conn.execute(f"DELETE FROM memory WHERE {_WHERE} AND substr(key,1,?)=?",
                         (*params, len(_PREFIX), _PREFIX))
