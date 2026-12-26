"""Delta-state handoffs: send what changed, prove where it lands.

A teammate usually hands work over by pasting history. The receiver then carries that
history for the rest of its session. This module sends a delta between two versions of a
JSON state instead, addressed by content hash:

    base   root hash of the state the sender believes the receiver holds
    ops    the paths that changed, each with the hash of the value it replaces
    next   root hash the receiver must arrive at

The hashes make a delta safe. A receiver on another base is stopped, and one that applies it
proves the result is what the sender meant. Only a result whose hash equals next is ever called
verified. A receiver may ask to merge onto a different base, and is told the result is not verified. Merkle (1987) hash trees give
cheap diffs too: equal hashes mean equal subtrees, so the walk visits only what changed.

Long strings are "stowed": the body goes to a content-addressed store on the computer the
team shares, and the state keeps a pointer with its hash. Kim et al. (2026) found that
deterministic pointers beat irrecoverable compression on long tasks. The same reasoning
applies between teammates.

No abbreviations or invented notation. Lee (2026) cites earlier work in which compressed notation
raised total tokens by 8% to 11% over JSON, when parsing failures forced extra calls. Envelopes are plain JSON that a model can read.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Union
from collections.abc import Iterator

from tokens import TokenCounter

Json = Union[None, bool, int, float, str, "list[Json]", "dict[str, Json]"]
# One operation: [verb, path, hash of the value it replaces, *arguments]. Its shape is checked when
# it is applied, because it arrives in a message and no annotation can vouch for that.
Op = list[Any]

VERSION: Final = "stowaway/1"
POINTER_KEY: Final = "$cargo"
# 64 bits. This guards against mistakes between cooperating agents, not against forgery.
ROOT_HEX: Final = 16


class HandoffError(ValueError):
    """Base class, so callers can catch every refusal at once."""


class BaseMismatch(HandoffError):
    """The receiver does not hold the state this delta was cut from, so it would not end up in step."""


class Conflict(HandoffError):
    """A teammate changed the same path. Someone has to choose."""


class Corrupt(HandoffError):
    """The bytes do not match their hash, or the envelope is malformed."""


def canonical(value: Json) -> str:
    """One spelling per value: sorted keys, no spaces, no NaN."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value: Json) -> str:
    """Merkle hash of a JSON value.

    Each node type has its own prefix byte, so a list can never collide with the string that
    spells it. Comparing hashes also avoids a Python trap: ``1 == 1.0 == True``, yet those are
    three different JSON values and a diff must see all three.
    """
    h = hashlib.sha256()
    if isinstance(value, dict):
        h.update(b"\x01")
        for key in sorted(value):
            if not isinstance(key, str):
                raise HandoffError(f"state keys must be strings, got {key!r}")
            encoded = key.encode()
            h.update(len(encoded).to_bytes(8, "big") + encoded + bytes.fromhex(digest(value[key])))
    elif isinstance(value, list):
        h.update(b"\x02")
        for item in value:
            h.update(bytes.fromhex(digest(item)))
    else:
        try:
            h.update(b"\x00" + canonical(value).encode())
        except (TypeError, ValueError) as error:
            raise HandoffError(f"not a JSON value: {value!r}") from error
    return h.hexdigest()


def root(value: Json) -> str:
    return digest(value)[:ROOT_HEX]


# --- diff and apply ---------------------------------------------------------------------
#
# Three operations, each a JSON array so it stays readable and small:
#   ["set", path, was, value]                 was is null when the key must be absent
#   ["del", path, was]
#   ["splice", path, was, start, count, new]  replace count list items at start
#
# A list is always addressed as a whole, through `was` on the list itself. Index paths would
# be shorter, but an index means something else once a teammate has inserted a row. Key
# collections by id and each entry gets its own path.


def _join(path: str, key: str) -> str:
    return f"{path}/{key.replace('~', '~0').replace('/', '~1')}"  # RFC 6901


def _split(path: str) -> list[str]:
    if path == "":
        return []
    if not isinstance(path, str) or not path.startswith("/"):
        raise Corrupt(f"bad path {path!r}")
    return [part.replace("~1", "/").replace("~0", "~") for part in path[1:].split("/")]


def diff(base: Json, new: Json, path: str = "") -> list[Op]:
    """Operations that turn ``base`` into ``new``."""
    if digest(base) == digest(new):
        return []
    was = root(base)
    replace: list[Op] = [["set", path, was, new]]
    if isinstance(base, dict) and isinstance(new, dict):
        ops: list[Op] = []
        for key in sorted(base.keys() | new.keys()):
            here = _join(path, key)
            if key not in new:
                ops.append(["del", here, root(base[key])])
            elif key not in base:
                ops.append(["set", here, None, new[key]])
            else:
                ops += diff(base[key], new[key], here)
        # A subtree rewritten almost entirely is cheaper to send whole.
        return ops if len(canonical([*ops])) <= len(canonical([*replace])) else replace
    if isinstance(base, list) and isinstance(new, list):
        old_hashes, new_hashes = [digest(v) for v in base], [digest(v) for v in new]
        shortest = min(len(base), len(new))
        start = 0
        while start < shortest and old_hashes[start] == new_hashes[start]:
            start += 1
        tail = 0
        while tail < shortest - start and old_hashes[-1 - tail] == new_hashes[-1 - tail]:
            tail += 1
        splice: list[Op] = [["splice", path, was, start, len(base) - start - tail, new[start : len(new) - tail]]]
        return splice if len(canonical([*splice])) <= len(canonical([*replace])) else replace
    return replace


_ABSENT: Final = object()


def _lookup(state: Json, parts: list[str]) -> Any:
    for part in parts:
        if not isinstance(state, dict) or part not in state:
            return _ABSENT
        state = state[part]
    return state


def apply_ops(state: Json, ops: list[Op]) -> Json:
    """Apply operations to a copy, checking every ``was`` hash.

    The check is per path, not per document. Two teammates who start from one base and touch
    different paths can both land, in either order, with no merge step. Touch the same path
    and the second sees a ``Conflict`` instead of overwriting the first.
    """
    result = copy.deepcopy(state)
    for op in ops:
        try:
            verb, path, was, *rest = op
            parts = _split(path)
        except (TypeError, ValueError) as error:
            raise Corrupt(f"malformed operation {op!r}") from error
        if (verb, len(rest)) not in {("set", 1), ("del", 0), ("splice", 3)}:
            raise Corrupt(f"malformed operation {op!r}")
        current = _lookup(result, parts)
        found = None if current is _ABSENT else root(current)
        if found != was:
            raise Conflict(f"{path or '/'} holds {found}, the delta expected {was}")
        if verb == "splice":
            start, count, items = rest
            valid = type(start) is int and type(count) is int and isinstance(items, list)
            if not (valid and isinstance(current, list) and 0 <= start <= start + count <= len(current)):
                raise Corrupt(f"splice does not fit {path!r}")
            current[start : start + count] = copy.deepcopy(items)
            continue
        if not parts:
            if verb == "del":
                raise Corrupt("cannot delete the root")
            result = copy.deepcopy(rest[0])
            continue
        parent = _lookup(result, parts[:-1])
        if not isinstance(parent, dict):
            raise Conflict(f"{path} has no parent here")
        if verb == "del":
            del parent[parts[-1]]
        else:
            parent[parts[-1]] = copy.deepcopy(rest[0])
    return result


# --- cargo hold --------------------------------------------------------------------------


class CargoHold:
    """A content-addressed store in a directory the team shares.

    Files are readable only by the user account that wrote them, because logs can hold secrets.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def path(self, sha: str) -> Path:
        # A pointer arrives in a message, so treat it as untrusted. Without this check a
        # "hash" of ../../somewhere would read outside the hold.
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise Corrupt(f"not a sha256: {sha!r}")
        return self.directory / sha[:2] / sha

    def put(self, text: str) -> str:
        data = text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        path = self.path(sha)
        if not path.exists():
            write_atomic(path, data)
        return sha

    def get(self, sha: str) -> str:
        path = self.path(sha)
        if not path.exists():
            raise Corrupt(f"cargo {sha[:12]} is not in {self.directory}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise Corrupt(f"cargo {sha[:12]} was modified on disk")
        return data.decode("utf-8")


def write_atomic(path: Path, data: bytes) -> None:
    """Write through a temporary file, so a teammate never reads half a file.

    A file that exists keeps its permissions. A new one is private to its owner. A symlink is
    refused, because replacing it would leave the real file unchanged and break the link.
    """
    if path.is_symlink():
        raise OSError(f"{path} is a symlink; nothing was written. Name the real file")
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    handle, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def stow(state: Json, hold: CargoHold, count: TokenCounter, limit: int = 400) -> Json:
    """Replace every string longer than ``limit`` tokens with a pointer into the hold."""
    if isinstance(state, dict):
        if POINTER_KEY in state:
            if set(state) == {POINTER_KEY, "tokens", "starts"}:
                return state  # already stowed, so stowing twice changes nothing
            raise HandoffError(f"{POINTER_KEY!r} is reserved")
        return {key: stow(value, hold, count, limit) for key, value in state.items()}
    if isinstance(state, list):
        return [stow(value, hold, count, limit) for value in state]
    if isinstance(state, str) and (size := count(state)) > limit:
        first_line = next((line.strip() for line in state.splitlines() if line.strip()), "")
        # The opening words let a receiver judge whether to open it, which keeps p low.
        return {POINTER_KEY: hold.put(state), "tokens": size, "starts": first_line[:80]}
    return state


def unstow(state: Json, hold: CargoHold) -> Json:
    """Resolve every pointer. Useful for tests; a receiver should open only what it needs."""
    if isinstance(state, dict):
        if POINTER_KEY in state:
            return hold.get(str(state[POINTER_KEY]))
        return {key: unstow(value, hold) for key, value in state.items()}
    if isinstance(state, list):
        return [unstow(value, hold) for value in state]
    return state


def pointers(state: Json) -> Iterator[str]:
    if isinstance(state, dict):
        if POINTER_KEY in state:
            yield str(state[POINTER_KEY])
        else:
            for value in state.values():
                yield from pointers(value)
    elif isinstance(state, list):
        for value in state:
            yield from pointers(value)


# --- envelopes ----------------------------------------------------------------------------


def seal(base: Json | None, new: Json, count: TokenCounter, *, ask: str = "") -> dict[str, Json]:
    """Build a delta, or a keyframe when there is no base or the delta would be larger."""
    keyframe: dict[str, Json] = {"v": VERSION, "kind": "keyframe", "next": root(new), "state": new}
    envelope = keyframe
    if base is not None:
        delta: dict[str, Json] = {
            "v": VERSION,
            "kind": "delta",
            "base": root(base),
            "next": root(new),
            "ops": [*diff(base, new)],
        }
        if count(canonical(delta)) < count(canonical(keyframe)):
            envelope = delta
    if ask:
        envelope["ask"] = ask
    return envelope


def open_envelope(envelope: Json, held: Json | None, *, merge: bool = False) -> tuple[Json, bool]:
    """Return the new state and whether its hash is the one the sender named.

    A delta cut from a state the receiver does not hold raises BaseMismatch, because an update was
    skipped, or arrived out of order, or someone else moved the state. With merge set, its
    changes are applied where they do not clash, and the flag is False: the result is a merge the
    sender has not seen, and it may lack changes from the update that was skipped.
    """
    if not isinstance(envelope, dict) or envelope.get("v") != VERSION:
        raise Corrupt("not a stowaway/1 envelope")
    if envelope.get("kind") == "keyframe" and "state" in envelope:
        if root(envelope["state"]) != envelope.get("next"):
            raise Corrupt("keyframe does not match its hash")
        return envelope["state"], True
    ops = envelope.get("ops")
    if envelope.get("kind") != "delta" or not isinstance(ops, list):
        raise Corrupt("envelope is neither a delta nor a keyframe")
    if held is None:
        raise BaseMismatch("no state held; ask the sender for a keyframe")
    if root(held) == envelope.get("next"):
        return held, True  # delivered twice, or already caught up; either way there is nothing to do
    operations: list[Op] = [op for op in ops if isinstance(op, list)]
    if len(operations) != len(ops):
        raise Corrupt("every operation must be a list")
    if root(held) == envelope.get("base"):
        try:
            state = apply_ops(held, operations)
        except Conflict as error:
            raise Corrupt(f"delta contradicts its own base: {error}") from error
        if root(state) != envelope.get("next"):
            raise Corrupt("delta applied but missed its target hash")
        return state, True
    if not merge:
        raise BaseMismatch(
            f"you hold {root(held)}, and this delta was cut from {str(envelope.get('base'))[:ROOT_HEX]!r}. "
            f"Not applied: {changed_paths(operations)}"
        )
    state = apply_ops(held, operations)
    return state, root(state) == envelope.get("next")


def changed_paths(ops: list[Op], most: int = 5) -> str:
    """How many changes, and where. Paths come from a message, so they are quoted and cut short."""
    paths = [ascii(str(op[1])[:80] or "/") for op in ops if len(op) > 1]
    more = f" and {len(paths) - most} more" if len(paths) > most else ""
    return f"{len(ops)} change{'' if len(ops) == 1 else 's'} at {', '.join(paths[:most])}{more}"


@dataclass(frozen=True, slots=True)
class Ledger:
    """Remembers, per channel and side, the last state sent or received."""

    directory: Path

    def _path(self, channel: str, side: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", channel):
            raise HandoffError(f"channel must be a simple name, got {channel!r}")
        return self.directory / "heads" / f"{channel}.{side}.json"

    def load(self, channel: str, side: str) -> Json | None:
        path = self._path(channel, side)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def save(self, channel: str, side: str, state: Json) -> None:
        write_atomic(self._path(channel, side), canonical(state).encode())
