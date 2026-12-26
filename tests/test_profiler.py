"""The bill has to add up, and a fix that does not pay must not be claimed."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import fixtures  # noqa: E402
import waste_profiler  # noqa: E402
from fare import GROK_4_7, Prices  # noqa: E402
from tokens import TokenCounter  # noqa: E402
from replay import Pricing, charges_by_origin, replay  # noqa: E402
from transcripts import Event, Session, TranscriptError, load  # noqa: E402
from waste_profiler import profile, progress, report, summary  # noqa: E402

COUNT = TokenCounter("estimate")
PRICING = Pricing(GROK_4_7, COUNT)


def chat(agent: str, *events: tuple[str, str, float], id: str = "s", **more: str) -> Session:
    return Session(
        id,
        agent,
        tuple(
            Event(kind, text, ts, **more) if kind in ("tool", "relay") else Event(kind, text, ts)
            for kind, text, ts in events
        ),
    )  # type: ignore[arg-type]


class LoaderCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def write(self, name: str, *records: object) -> Path:
        path = self.folder / name
        path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in records), encoding="utf-8")
        return path

    def sample(self) -> list[Session]:
        return load([self.write("team.jsonl", *fixtures.team_transcript())])


class ReplayTests(LoaderCase):
    def test_a_two_call_bill_by_hand(self) -> None:
        system, reply, ask = "rules " * 100, "done " * 20, "next " * 10
        bill = replay(
            [chat("a", ("system", system, 0), ("assistant", reply, 1), ("user", ask, 2), ("assistant", reply, 3))],
            PRICING,
        )
        s, r, u = COUNT(system), COUNT(reply), COUNT(ask)
        expected = (s * 2.0 + r * 6.0) + ((s + r) * 0.5 + u * 2.0 + r * 6.0)
        self.assertAlmostEqual(bill.dollars, expected / 1e6)
        self.assertEqual((bill.calls, bill.cached), (2, s + r))

    def test_an_idle_gap_empties_the_cache(self) -> None:
        events = [("system", "rules " * 100, 0), ("assistant", "ok", 1), ("user", "go", 2), ("assistant", "ok", 1000)]
        self.assertEqual(replay([chat("a", *events)], PRICING).cached, 0)

    def test_origin_charges_add_up_to_the_bill(self) -> None:
        sessions = self.sample()
        bill = replay(sessions, PRICING)
        self.assertAlmostEqual(sum(bill.by_origin.values()), bill.dollars, places=9)
        self.assertAlmostEqual(sum(d for _, d, _ in charges_by_origin(bill)), bill.dollars, places=9)

    def test_the_long_context_tier_is_counted(self) -> None:
        prices = Prices(tier_threshold=100)
        bill = replay([chat("a", ("user", "word " * 500, 0), ("assistant", "ok", 1))], Pricing(prices, COUNT))
        self.assertEqual(bill.cliff_calls, 1)

    def test_the_sender_pays(self) -> None:
        body = "\n".join(f"finding {n} in module {n * 7}" for n in range(400))
        sender = chat("scout", ("user", "look", 0), ("assistant", body, 1), id="a")
        reader = Session(
            "b",
            "builder",
            (
                Event("relay", body, 2, sender="scout"),
                Event("assistant", "ok", 3),
                Event("user", "go", 4),
                Event("assistant", "ok", 5),
            ),
        )
        bill = replay([sender, reader], PRICING)
        charged = {who: dollars for who, dollars, _ in charges_by_origin(bill)}
        self.assertEqual(max(charged, key=charged.__getitem__).split(":")[-1].split(" ")[0], "scout")


class FixTests(LoaderCase):
    def test_savings_sum_to_the_gap_and_are_never_negative(self) -> None:
        result = profile(self.sample(), COUNT)
        self.assertTrue(all(s.dollars > 0 for s in result.savings))
        self.assertAlmostEqual(
            sum(s.dollars for s in result.savings), result.before.dollars - result.after_dollars, places=6
        )

    def test_a_fix_that_costs_money_is_dropped(self) -> None:
        def worse(sessions, pricing):  # type: ignore[no-untyped-def]
            longer = [s.with_texts({0: s.events[0].text + " padding" * 5000}) for s in sessions]
            return longer, [waste_profiler.Site(s.id, s.agent, "user", 0, 1, "") for s in sessions]

        bad = waste_profiler.WasteClass("worse", "Worse", "Do not.", "test", worse)
        with mock.patch.object(waste_profiler, "WASTE", (bad,)):
            result = profile(self.sample(), COUNT)
        self.assertEqual(result.savings, [])
        self.assertAlmostEqual(result.after_dollars, result.before.dollars)

    def test_a_wake_that_did_something_is_kept(self) -> None:
        busy = Session(
            "r",
            "watch",
            (Event("user", "Check the inbox. " * 40, 0), Event("assistant", "Filed 3 tickets and paged the owner.", 1)),
            routine="inbox",
        )
        quiet = Session(
            "q",
            "watch",
            (Event("user", "Check the inbox. " * 40, 9000), Event("assistant", "Nothing new.", 9001)),
            routine="inbox",
        )
        kept, sites = waste_profiler.fix_empty_wakes([busy, quiet], PRICING)
        self.assertEqual([s.session for s in sites], ["q"])
        self.assertIn("r", [s.id for s in kept])

    def test_fixes_do_not_edit_their_input(self) -> None:
        sessions = self.sample()
        before = repr(sessions)
        profile(sessions, COUNT)
        self.assertEqual(repr(sessions), before)


class ReportTests(LoaderCase):
    def test_no_transcript_text_leaks(self) -> None:
        path = self.write(
            "t.jsonl",
            *[
                {"session": f"s{n}", "agent": "a", "kind": k, "text": t, "ts": n * 10 + i}
                for n in range(6)
                for i, (k, t) in enumerate(
                    (
                        ("system", "SECRETWORD rules " * 200),
                        ("tool", "SECRETWORD row\n" * 900),
                        ("assistant", "SECRETWORD"),
                        ("tool", "SECRETWORD row\n" * 900),
                        ("assistant", "ok"),
                    )
                )
            ],
        )
        sessions = load([path])
        self.assertNotIn("SECRETWORD", report(profile(sessions, COUNT), sessions))

    def test_progress_compares_shares(self) -> None:
        old = summary(profile(self.sample(), COUNT))
        new = {**old, "fixes": [{**f, "dollars": f["dollars"] / 2} for f in old["fixes"] if f["key"] != "filler"]}
        text = progress(old, new)
        self.assertIn("raw-logs", text)
        self.assertRegex(text, r"raw-logs: .* down")
        self.assertRegex(text, r"filler: .* gone")
        for broken in ({}, {**old, "counter": "other"}):
            with self.assertRaises(ValueError):
                progress(broken, new)

    def test_a_clean_team_gets_one_line(self) -> None:
        sessions = [chat("a", ("user", "hello there", 0), ("assistant", "A real answer with content.", 1))]
        text = report(profile(sessions, COUNT), sessions)
        self.assertEqual(text.count("\n"), 1)
        self.assertIn("Nothing to do", text)

    def test_replay_error_is_reported_against_billed_usage(self) -> None:
        path = self.write(
            "u.jsonl",
            {"role": "user", "content": "word " * 300},
            {
                "role": "assistant",
                "content": "ok",
                "usage": {"input_tokens": 600, "input_tokens_details": {"cached_tokens": 0}},
            },
        )
        self.assertIsNotNone(profile(load([path]), COUNT).replay_error)


class LoaderTests(LoaderCase):
    def test_chat_blocks(self) -> None:
        path = self.write(
            "c.jsonl",
            {
                "type": "user",
                "sessionId": "x",
                "timestamp": "2026-12-26T00:00:00Z",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hi"},
                        {"type": "tool_result", "name": "ls", "content": [{"type": "text", "text": "a b"}]},
                    ],
                },
            },
            {
                "type": "assistant",
                "sessionId": "x",
                "timestamp": "2026-12-26T00:00:05Z",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "one"}, {"type": "tool_use", "name": "ls", "input": {"p": 1}}],
                },
            },
        )
        (session,) = load([path])
        self.assertEqual([e.kind for e in session.events], ["user", "tool", "assistant"])
        self.assertEqual(session.calls, 1)
        self.assertEqual(session.events[2].ts - session.events[0].ts, 5)  # type: ignore[operator]

    def test_markdown(self) -> None:
        (session,) = load([self.write("m.md", "## User\nhi\n## Tool: ls\na b\n## Assistant\ndone\n")])
        self.assertEqual([(e.kind, e.tool) for e in session.events], [("user", ""), ("tool", "ls"), ("assistant", "")])

    def test_bad_input_names_the_line(self) -> None:
        with self.assertRaisesRegex(TranscriptError, r"b\.jsonl:2"):
            load([self.write("b.jsonl", {"role": "user", "content": "x"}, "{nope")])
        with self.assertRaisesRegex(TranscriptError, "expected an object"):
            load([self.write("l.jsonl", [1])])
        with self.assertRaises(TranscriptError):
            load([self.folder / "missing.jsonl"])

    def test_unknown_records_are_skipped(self) -> None:
        self.assertEqual(load([self.write("k.jsonl", {"type": "heartbeat"}, "", {"role": "user"})]), [])


if __name__ == "__main__":
    unittest.main()
