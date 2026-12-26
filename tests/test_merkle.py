"""Handoffs must rebuild the exact state, or refuse. There is no third outcome."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import random  # noqa: E402
import stat  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402

import merkle  # noqa: E402
from merkle import BaseMismatch, CargoHold, Conflict, Corrupt, HandoffError  # noqa: E402
from tokens import TokenCounter  # noqa: E402

COUNT = TokenCounter("estimate")


def random_json(rng: random.Random, depth: int = 3) -> merkle.Json:
    if depth == 0 or rng.random() < 0.3:
        return rng.choice([None, True, False, 0, 1, 1.0, -2.5, "", "a/b", "x~y", "é", "word " * rng.randint(0, 4)])
    if rng.random() < 0.4:
        return [random_json(rng, depth - 1) for _ in range(rng.randint(0, 5))]
    return {
        rng.choice(["a", "b", "c/d", "~", "", "e f"]) + str(rng.randint(0, 2)): random_json(rng, depth - 1)
        for _ in range(rng.randint(0, 5))
    }


def mutate(rng: random.Random, value: merkle.Json) -> merkle.Json:
    value = json.loads(json.dumps(value))
    if isinstance(value, dict) and value and rng.random() < 0.8:
        key = rng.choice(sorted(value))
        if rng.random() < 0.25:
            del value[key]
        else:
            value[key] = mutate(rng, value[key])
        return value
    if isinstance(value, list) and value and rng.random() < 0.8:
        at = rng.randrange(len(value))
        choice = rng.random()
        if choice < 0.3:
            value.insert(at, random_json(rng, 1))
        elif choice < 0.6:
            del value[at]
        else:
            value[at] = mutate(rng, value[at])
        return value
    return random_json(rng, 2)


class HashTests(unittest.TestCase):
    def test_equal_in_python_is_not_equal_in_json(self) -> None:
        self.assertEqual(len({merkle.digest(v) for v in (1, 1.0, True, "1", [1], {"1": 1})}), 6)

    def test_key_order_does_not_matter(self) -> None:
        self.assertEqual(merkle.digest({"a": 1, "b": 2}), merkle.digest({"b": 2, "a": 1}))

    def test_non_json_is_refused(self) -> None:
        for bad in (float("nan"), {1: 2}, {"a": {1, 2}}):
            with self.assertRaises(HandoffError):
                merkle.digest(bad)  # type: ignore[arg-type]


class DeltaTests(unittest.TestCase):
    def test_random_states_round_trip(self) -> None:
        rng = random.Random(9)
        deltas = 0
        for _ in range(1500):
            base = random_json(rng, 4)
            new = base
            for _ in range(rng.randint(0, 4)):
                new = mutate(rng, new)
            self.assertEqual(merkle.digest(merkle.apply_ops(base, merkle.diff(base, new))), merkle.digest(new))
            envelope = json.loads(merkle.canonical(merkle.seal(base, new, COUNT)))
            deltas += envelope["kind"] == "delta"
            state, exact = merkle.open_envelope(envelope, base)
            self.assertTrue(exact)
            self.assertEqual(merkle.digest(state), merkle.digest(new))
        self.assertGreater(deltas, 100)  # the test would prove little if every case were a keyframe

    def test_one_change_in_a_large_state_is_a_small_delta(self) -> None:
        base = {"tasks": {f"T{n}": {"status": "todo", "title": f"Task number {n}"} for n in range(200)}}
        new = json.loads(json.dumps(base))
        new["tasks"]["T7"]["status"] = "done"
        self.assertEqual(merkle.diff(base, new), [["set", "/tasks/T7/status", merkle.root("todo"), "done"]])

    def test_applying_does_not_touch_the_original(self) -> None:
        base = {"a": [1, 2]}
        merkle.apply_ops(base, merkle.diff(base, {"a": [1, 3]}))
        self.assertEqual(base, {"a": [1, 2]})

    def test_teammates_on_different_paths_merge_in_either_order(self) -> None:
        base = {"a": {"x": 1}, "b": {"y": 1}, "pad": "z" * 200}
        left = merkle.diff(base, {**base, "a": {"x": 2}})
        right = merkle.diff(base, {**base, "b": {"y": 2}})
        one = merkle.apply_ops(merkle.apply_ops(base, left), right)
        two = merkle.apply_ops(merkle.apply_ops(base, right), left)
        self.assertEqual(one, two)
        self.assertEqual((one["a"], one["b"]), ({"x": 2}, {"y": 2}))  # type: ignore[index, call-overload]

    def test_teammates_on_one_path_conflict(self) -> None:
        base = {"a": 1, "pad": "z" * 200}
        moved = merkle.apply_ops(base, merkle.diff(base, {**base, "a": 2}))
        with self.assertRaises(Conflict):
            merkle.apply_ops(moved, merkle.diff(base, {**base, "a": 3}))

    def test_a_list_changed_by_both_conflicts_even_at_different_indexes(self) -> None:
        base = {"rows": list(range(40)), "pad": "z" * 200}
        left = merkle.apply_ops(base, merkle.diff(base, {**base, "rows": [99, *range(1, 40)]}))
        with self.assertRaises(Conflict):
            merkle.apply_ops(left, merkle.diff(base, {**base, "rows": [*range(39), 99]}))

    def test_a_merge_is_reported_as_not_exact(self) -> None:
        base = {"a": 1, "b": 1, "pad": "z" * 400}
        envelope = merkle.seal(base, {**base, "a": 2}, COUNT)
        self.assertEqual(envelope["kind"], "delta")
        with self.assertRaises(BaseMismatch):
            merkle.open_envelope(envelope, {**base, "b": 2})
        state, exact = merkle.open_envelope(envelope, {**base, "b": 2}, merge=True)
        self.assertFalse(exact)
        self.assertEqual((state["a"], state["b"]), (2, 2))  # type: ignore[index, call-overload]


class EnvelopeTests(unittest.TestCase):
    base = {"a": 1, "pad": "z" * 400}
    new = {"a": 2, "pad": "z" * 400}

    def test_no_base_means_a_keyframe(self) -> None:
        self.assertEqual(merkle.seal(None, self.new, COUNT)["kind"], "keyframe")

    def test_a_delta_without_its_base_is_refused(self) -> None:
        with self.assertRaises(BaseMismatch):
            merkle.open_envelope(merkle.seal(self.base, self.new, COUNT), None)

    def test_a_merge_that_reaches_the_senders_state_is_exact(self) -> None:
        # The receiver is behind on "a", and this delta happens to set it.
        envelope = merkle.seal(self.base, self.new, COUNT)
        envelope["base"] = "0" * 16
        self.assertEqual(merkle.open_envelope(envelope, self.base, merge=True), (self.new, True))

    def test_delivery_is_idempotent(self) -> None:
        envelope = merkle.seal(self.base, self.new, COUNT)
        state, _ = merkle.open_envelope(envelope, self.base)
        self.assertEqual(merkle.open_envelope(envelope, state), (state, True))

    def test_tampering_is_caught(self) -> None:
        delta = merkle.seal(self.base, self.new, COUNT)
        delta["ops"][0][3] = 7  # type: ignore[index, call-overload]
        with self.assertRaises(Corrupt):
            merkle.open_envelope(delta, self.base)
        keyframe = merkle.seal(None, self.new, COUNT)
        keyframe["state"] = self.base
        with self.assertRaises(Corrupt):
            merkle.open_envelope(keyframe, None)

    def test_malformed_envelopes_are_corrupt_not_crashes(self) -> None:
        held = {"a": [1, 2]}
        was = merkle.root([1, 2])
        for ops in (
            [["set"]],
            [[]],
            [["jump", "/a", was]],
            [["set", "a", was, 1]],
            [["splice", "/a", was, 1, 9, []]],
            [["splice", "/a", was, -1, 1, []]],
            [["splice", "/a", was, True, 1, []]],
            [["del", "", merkle.root(held)]],
            ["x"],
            [7],
        ):
            with self.subTest(ops=ops), self.assertRaises(HandoffError):
                merkle.open_envelope(
                    {"v": merkle.VERSION, "kind": "delta", "base": merkle.root(held), "next": "0", "ops": ops}, held
                )  # type: ignore[dict-item]
        for junk in (None, [], {}, {"v": "stowaway/2"}, {"v": merkle.VERSION, "kind": "delta"}):
            with self.assertRaises(HandoffError):
                merkle.open_envelope(junk, held)  # type: ignore[arg-type]


class WriteTests(unittest.TestCase):
    def test_permissions_are_kept_and_symlinks_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            real, link = Path(folder, "real"), Path(folder, "link")
            for mode in (0o644, 0o600, 0o755):
                real.write_bytes(b"old")
                real.chmod(mode)
                merkle.write_atomic(real, b"new")
                self.assertEqual((real.read_bytes(), stat.S_IMODE(real.stat().st_mode)), (b"new", mode))
            link.symlink_to(real)
            with self.assertRaises(OSError):
                merkle.write_atomic(link, b"other")
            self.assertTrue(link.is_symlink())
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["link", "real"])


class CargoTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.hold = CargoHold(temporary.name)

    def test_long_strings_stow_and_return(self) -> None:
        state = {"log": "line of text\n" * 900, "short": "ok", "many": ["x " * 2000]}
        stowed = merkle.stow(state, self.hold, COUNT)
        self.assertLess(COUNT(merkle.canonical(stowed)), 200)
        self.assertEqual(merkle.unstow(stowed, self.hold), state)
        self.assertEqual(len(list(merkle.pointers(stowed))), 2)
        self.assertEqual(merkle.stow(stowed, self.hold, COUNT), stowed)

    def test_the_pointer_key_is_reserved(self) -> None:
        with self.assertRaises(HandoffError):
            merkle.stow({merkle.POINTER_KEY: "mine"}, self.hold, COUNT)

    def test_a_modified_file_is_caught(self) -> None:
        sha = self.hold.put("the truth")
        self.hold.path(sha).write_text("not the truth", encoding="utf-8")
        with self.assertRaises(Corrupt):
            self.hold.get(sha)

    def test_a_pointer_cannot_leave_the_hold(self) -> None:
        for bad in ("../../etc/passwd", "", "A" * 64, "0" * 63, "0" * 64):
            with self.assertRaises(Corrupt):
                self.hold.get(bad)

    def test_channel_names_cannot_leave_the_ledger(self) -> None:
        ledger = merkle.Ledger(self.hold.directory)
        for bad in ("../x", "", ".hidden", "a/b"):
            with self.assertRaises(HandoffError):
                ledger.load(bad, "sent")


if __name__ == "__main__":
    unittest.main()
