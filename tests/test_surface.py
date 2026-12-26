"""Deferring a tool must be a decision with a price, not a reflex."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json
import random
import tempfile
import time
import unittest

import fare
import fixtures
from surface_audit import CatalogError, Usage, audit_surface, compare_catalogs, load_catalog, observe, surface_report
from tokens import TokenCounter
from transcripts import Event, Session, load

COUNT = TokenCounter("estimate")


def tool(name: str, words: int = 200, **extra: object) -> dict[str, object]:
    return {"name": name, "description": f"Does {name} things. " + "detail " * words, "inputSchema": {}, **extra}


class PriceTests(unittest.TestCase):
    def test_threshold_is_where_the_two_bills_meet(self) -> None:
        shape = {"stub": 15, "calls": 8, "context": 9000}
        at = fare.pin_or_defer(2500, use_probability=0.5, **shape).threshold  # type: ignore[arg-type]
        self.assertTrue(0 < at < 1)
        tie = fare.pin_or_defer(2500, use_probability=at, **shape)  # type: ignore[arg-type]
        self.assertAlmostEqual(tie.pin, tie.defer, places=6)

    def test_matches_a_walk_through_every_arrival_time(self) -> None:
        schema, stub, calls, context, p, k = 1800, 20, 15, 7000, 0.3, fare.GROK_4_7.rho
        walked = 0.0
        for arrival in range(1, calls + 1):  # a need is equally likely to arise on each call
            loaded = schema * (1 + (calls - arrival) * k)
            walked += (loaded + 40 * 3 + k * context) / calls
        got = fare.pin_or_defer(schema, stub=stub, calls=calls, context=context, use_probability=p)
        self.assertAlmostEqual(got.defer, stub * calls * k + p * walked, places=6)

    def test_a_tool_used_first_thing_stays_pinned(self) -> None:
        shape = {"stub": 15, "calls": 30, "context": 5000, "use_probability": 1.0}
        self.assertEqual(fare.pin_or_defer(2500, **shape).verdict, "defer")  # type: ignore[arg-type]
        self.assertEqual(fare.pin_or_defer(2500, rides=30, **shape).verdict, "pin")  # type: ignore[arg-type]

    def test_tiny_or_busy_tools_stay_pinned(self) -> None:
        self.assertEqual(fare.pin_or_defer(40, stub=15, calls=20, context=20_000, use_probability=0.2).verdict, "pin")
        self.assertEqual(fare.pin_or_defer(900, stub=15, calls=5, context=20_000, use_probability=0.9).verdict, "pin")


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def load(self, value: object) -> list[tuple[str, str]]:
        path = self.folder / "tools.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return [(item.source, item.name) for item in load_catalog([path])]

    def test_catalogue_shapes(self) -> None:
        a, b = tool("a"), tool("b")
        self.assertEqual(self.load([a, b]), [("tools", "a"), ("tools", "b")])
        self.assertEqual(self.load({"result": {"tools": [a]}}), [("tools", "a")])
        self.assertEqual(self.load({"git": {"tools": [a]}, "mail": [b]}), [("git", "a"), ("mail", "b")])
        self.assertEqual(self.load([{"type": "function", "function": a}]), [("tools", "a")])

    def test_skills_count_only_their_catalogue_line(self) -> None:
        for name in ("one", "two"):
            (self.folder / name).mkdir()
            text = f"---\nname: {name}\ndescription: >\n  Use when the {name} thing\n  happens.\n---\n" + "body " * 900
            (self.folder / name / "SKILL.md").write_text(text, encoding="utf-8")
        items = load_catalog([self.folder])
        self.assertEqual(items[0].text, "one: Use when the one thing happens.")

    def test_bad_catalogues_are_errors(self) -> None:
        for text in ("{nope", "[]", '{"a": 1}'):
            path = self.folder / "bad.json"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(CatalogError):
                load_catalog([path])


class FolderTests(unittest.TestCase):
    def test_links_out_of_the_folder_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            inside, outside = Path(temporary, "in"), Path(temporary, "out")
            for folder, name in ((inside / "mine", "mine"), (outside, "secret")):
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n", encoding="utf-8")
            (inside / "file").mkdir()
            (inside / "file" / "SKILL.md").symlink_to(outside / "SKILL.md")
            (inside / "folder").symlink_to(outside, target_is_directory=True)
            self.assertEqual([item.name for item in load_catalog([inside])], ["mine"])


class AuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.items = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.json"
            path.write_text(json.dumps([tool("busy"), tool("idle"), tool("wrapped")]), encoding="utf-8")
            self.items = load_catalog([path])
        turn = [Event("assistant", "thinking about it")] * 12
        self.sessions = [
            Session(
                str(n), "a", (Event("tool", "ok", tool="busy"), Event("assistant", 'Call({"tool":"wrapped"})'), *turn)
            )
            for n in range(20)
        ]

    def test_only_the_unused_tool_is_deferred(self) -> None:
        result = audit_surface(self.items, COUNT, self.sessions)
        self.assertEqual([v.item.name for v in result.deferred], ["idle"])
        self.assertIn("defer t/idle", surface_report(result))

    def test_nothing_is_deferred_when_the_search_tool_costs_more(self) -> None:
        small = [item for item in self.items if item.name == "busy"]
        self.assertEqual(audit_surface(small, COUNT, self.sessions).deferred, [])

    def test_no_transcripts_is_said_out_loud(self) -> None:
        self.assertIn("no transcripts given", surface_report(audit_surface(self.items, COUNT)))

    def catalogue(self, called: int, uncalled: int) -> list:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.json"
            names = [f"called_{i}" for i in range(called)] + [f"idle_{i}" for i in range(uncalled)]
            path.write_text(json.dumps([tool(name) for name in names]), encoding="utf-8")
            return load_catalog([path])

    def sessions_calling(self, names: list[str], count: int) -> list[Session]:
        events = [Event("tool", "ok", tool=name) for name in names]
        events += [Event("assistant", "thinking about it")] * 22
        return [Session(str(n), "a", tuple(events)) for n in range(count)]

    def test_one_session_keeps_the_tools_it_called(self) -> None:
        called = [f"called_{i}" for i in range(14)]
        result = audit_surface(self.catalogue(14, 71), COUNT, self.sessions_calling(called, 1))
        deferred = {v.item.name for v in result.deferred}
        self.assertEqual(deferred & set(called), set())
        self.assertEqual(len(deferred), 71)
        self.assertTrue(all(name.startswith("idle_") for name in deferred))
        text = surface_report(result, top=100)
        self.assertIn("Load 71 on demand", text)
        self.assertIn("Only 1 session observed, so the use estimates are tentative.", text)
        self.assertIn("14 tools were called in the observed sessions and stay pinned.", text)
        # The estimate itself is left as Laplace's rule gives it, and said to be tentative.
        idle = next(v for v in result.verdicts if v.item.name == "idle_0")
        self.assertAlmostEqual(idle.use, 1 / 3)
        busy = next(v for v in result.verdicts if v.item.name == "called_0")
        self.assertAlmostEqual(busy.use, 2 / 3)
        self.assertEqual(busy.used_in, 1)

    def test_two_sessions_keep_a_tool_called_in_one_of_them(self) -> None:
        items = self.catalogue(1, 3)
        sessions = self.sessions_calling(["called_0"], 1) + self.sessions_calling([], 1)
        result = audit_surface(items, COUNT, sessions)
        self.assertEqual(sorted(v.item.name for v in result.deferred), ["idle_0", "idle_1", "idle_2"])
        self.assertIn("Only 2 sessions observed", surface_report(result))

    def test_enough_sessions_let_the_price_decide_again(self) -> None:
        items = self.catalogue(1, 2)
        # Called in 1 of 10 sessions: a rare tool, and the sample is large enough to say so.
        sessions = self.sessions_calling(["called_0"], 1) + self.sessions_calling([], 9)
        result = audit_surface(items, COUNT, sessions)
        self.assertFalse(result.small_sample)
        self.assertEqual(result.held, [])
        self.assertIn("called_0", {v.item.name for v in result.deferred})
        self.assertIn("called in 1 of 10 sessions", surface_report(result))
        # Called in every one of 10 sessions: stays pinned by price, as before.
        always = audit_surface(items, COUNT, self.sessions_calling(["called_0"], 10))
        self.assertNotIn("called_0", {v.item.name for v in always.deferred})

    def test_tools_called_in_every_session_stay_pinned_however_many_there_are(self) -> None:
        called = [f"called_{i}" for i in range(14)]
        items = self.catalogue(14, 71)
        # Each tool is first needed on a different call, so the late ones look cheap to defer.
        events = [event for name in called for event in (Event("assistant", "next"), Event("tool", "ok", tool=name))]
        events += [Event("assistant", "follow-up")] * 8
        for count in (1, 2, 3, 4, 5, 6, 8, 9, 10, 20):
            with self.subTest(sessions=count):
                result = audit_surface(items, COUNT, [Session(str(n), "a", tuple(events)) for n in range(count)])
                self.assertEqual({v.item.name for v in result.deferred}, {f"idle_{i}" for i in range(71)})
                self.assertEqual(result.small_sample, count < 3)
                if count >= 3:
                    self.assertTrue(result.held)
                    self.assertIn(f"{len(result.held)} called tools stay pinned", surface_report(result))

    def test_the_use_bound_closes_in_as_sessions_accumulate(self) -> None:
        def bound(used: int, sessions: int) -> float:
            return Usage(sessions, 20.0, 9000.0, {"x": used}, {}).highest_plausible_use("x")

        self.assertEqual([bound(n, n) for n in (1, 3, 20)], [1.0, 1.0, 1.0])
        self.assertAlmostEqual(bound(2, 3), 0.922, places=3)
        self.assertGreater(bound(2, 3), bound(20, 30))
        self.assertGreater(bound(20, 30), bound(200, 300))
        self.assertGreater(bound(200, 300), 2 / 3)

    def test_a_tool_used_in_most_sessions_is_held_and_a_rare_one_is_not(self) -> None:
        items = self.catalogue(2, 20)
        often = self.sessions_calling(["called_0"], 4) + self.sessions_calling(["called_1"], 1)
        deferred = {v.item.name for v in audit_surface(items, COUNT, often).deferred}
        self.assertNotIn("called_0", deferred)
        self.assertIn("called_1", deferred)

    def test_a_transcript_without_a_reply_is_not_a_session(self) -> None:
        silent = [Session(f"u{n}", "a", (Event("user", "hello?"),)) for n in range(5)]
        result = audit_surface(self.catalogue(1, 9), COUNT, self.sessions_calling(["called_0"], 1) + silent)
        self.assertEqual(result.usage.sessions, 1)
        self.assertTrue(result.small_sample)
        self.assertEqual(observe(silent, [], COUNT).sessions, 0)

    def test_mentions_are_not_calls(self) -> None:
        items = self.catalogue(2, 3)

        def used(text: str) -> set[str]:
            return set(observe([Session("s", "a", (Event("assistant", text),))], items, COUNT).used_in)

        self.assertEqual(used('I will not use idle_1(x). Options: "idle_2", idle_0 or called_0.'), set())
        for text in (
            'called_0({"id": 1})',
            "Now called_0() again",
            'x = await called_0("a")',
            "called_0(...)",
            'Call({"tool": "called_0", "arguments": {}})',
            r'Call({"body": "{\"name\": \"called_0\"}"})',
        ):
            with self.subTest(text=text):
                self.assertEqual(used(text), {"called_0"})

    def test_a_long_unbroken_string_takes_no_time(self) -> None:
        items = self.catalogue(1, 1)
        for text in ("a0" * 20_000, "a0" * 500_000, '"' + "a." * 20_000, "called_0(" + "-" * 40_000, "\n" * 40_000):
            started = time.perf_counter()
            audit_surface(items, COUNT, [Session("s", "a", (Event("assistant", text),))])
            # 40 KB took 10.93 s before the search was anchored to the front of a name.
            self.assertLess(time.perf_counter() - started, 1, text[:12])

    def test_near_duplicates_are_paired(self) -> None:
        world = fixtures.tool_world().catalog[:1]
        twin = {**world[0], "name": "copy_of_it", "server": "other"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.json"
            path.write_text(json.dumps([*world, twin, tool("different")]), encoding="utf-8")
            result = audit_surface(load_catalog([path]), COUNT)
        self.assertEqual(len(result.twins), 1)


class SessionCountTests(unittest.TestCase):
    """What a folder of saved files really holds."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_pages_silence_and_documents_do_not_inflate_the_count(self) -> None:
        call = {"type": "tool_use", "name": "called_0", "input": {}}
        messages = [{"role": "user", "position": 0, "content": [{"type": "text", "text": "go"}]}]
        messages += [{"role": "assistant", "position": n, "content": [call]} for n in range(1, 10)]
        for page, part in enumerate((messages[6:], messages[3:7], messages[:4])):  # newest first, overlapping
            text = json.dumps({"label": 'agent "Ann" (id-1)', "messages": part})
            (self.folder / f"page{page}.json").write_text(text, encoding="utf-8")
        for n in range(2):
            line = json.dumps({"session": f"quiet{n}", "agent": "Ann", "kind": "user", "text": "anyone there?"})
            (self.folder / f"quiet{n}.jsonl").write_text(line, encoding="utf-8")
        (self.folder / "README.md").write_text("# Tool\n\n## System requirements\n\nPython.\n", encoding="utf-8")
        (self.folder / "G.md").write_text("## User guide\n\nRead me.\n\n## Assistant settings\n\nNone.\n", encoding="utf-8")
        sessions = load([self.folder])
        self.assertEqual(sorted(s.id for s in sessions), ["id-1", "quiet0", "quiet1"])
        usage = observe(sessions, [], COUNT)
        self.assertEqual((usage.sessions, usage.calls), (1, 9.0))


class CompareTests(unittest.TestCase):
    def test_reordering_is_told_apart_from_change(self) -> None:
        tools = [tool("a", 5), tool("b", 5)]
        old = json.dumps(tools)
        shuffled = json.dumps([dict(reversed(list(t.items()))) for t in reversed(tools)])
        self.assertIn("same tools in different bytes", compare_catalogs(old, shuffled, COUNT))
        self.assertIn("tools themselves changed", compare_catalogs(old, json.dumps([*tools, tool("c", 5)]), COUNT))
        self.assertEqual(compare_catalogs(old, old, COUNT), "byte-identical")


class WakeTests(unittest.TestCase):
    def test_the_interval_is_the_cheapest_one(self) -> None:
        cost, rate, value = 0.03, 0.2, 0.05
        hourly = lambda t: cost / t + value * rate * t / 2  # noqa: E731
        best = fare.wake_interval(cost, rate, value)
        self.assertTrue(all(hourly(best) <= hourly(best * k) for k in (0.5, 0.9, 1.1, 2.0)))
        self.assertAlmostEqual(fare.implied_value_of_an_hour(cost, rate, best), value)

    def test_the_rate_is_recovered_from_empty_runs(self) -> None:
        rng, rate, hours, runs = random.Random(6), 0.15, 4.0, 20_000
        empty = sum(rng.expovariate(rate) > hours for _ in range(runs))
        self.assertAlmostEqual(fare.event_rate(runs, empty, hours), rate, delta=0.01)

    def test_extremes_stay_finite(self) -> None:
        self.assertGreater(fare.event_rate(5, 0, 1.0), fare.event_rate(5, 5, 1.0))
        self.assertGreater(fare.event_rate(5, 5, 1.0), 0)


if __name__ == "__main__":
    unittest.main()
