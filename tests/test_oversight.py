"""Look at the right bots, and flag only the routines that deserve it."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json
import tempfile
import unittest

from fare import GROK_4_7
from replay import Pricing
from team_oversight import (
    Evidence,
    audit_fleet,
    fleet_report,
    gather_evidence,
    load_routines,
    parse_cron,
    parse_usage,
    triage,
    triage_report,
)
from tokens import TokenCounter
from transcripts import Event, Session

COUNT = TokenCounter("estimate")
QUIET = "Check the build queue for failures. If there is nothing new, stop without sending a message."
USAGE = """Plan: Example
Usage over the last 7 days, by bot and routine, as shares of all usage in that period:
- Lead: planning (main): 45%
  - Daily guide: 1%, about 7 runs a week
  - Not from a routine: 44%
- Builder: 20%
  - Poll queue: 15%, about 168 runs a week
  - Not from a routine: 5%
- Tester: 7%
- Other bots: 28%
  - Inbox check: <1%, about 5 runs a week
  - Not from a routine: 27%
"""


class TriageTests(unittest.TestCase):
    def test_picks_the_few_that_matter(self) -> None:
        result = triage(parse_usage(USAGE))
        self.assertEqual([b.name for b in result.read], ["Lead: planning (main)", "Builder"])
        self.assertAlmostEqual(result.covered, 0.65)
        self.assertAlmostEqual(result.routine_share, 0.165)
        text = triage_report(result)
        self.assertIn("Builder: 20%, mostly routines", text)
        self.assertIn("Audit the fleet too", text)

    def test_other_bots_is_not_a_bot(self) -> None:
        self.assertNotIn("Other bots", [b.name for b in triage(parse_usage(USAGE), cover=1.0, most=9).read])

    def test_small_routine_share_skips_the_fleet(self) -> None:
        self.assertIn("will not move the total", triage_report(triage(parse_usage("- A: 90%\n  - R: 1%\n- B: 9%"))))

    def test_unreadable_usage_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_usage("Weekly usage limit: 60% used.")


class CronTests(unittest.TestCase):
    def test_runs_per_week(self) -> None:
        for cron, runs in {
            "0 9 * * *": 7,
            "*/15 * * * *": 672,
            "0 9 * * mon-fri": 5,
            "30 6,18 * * 1": 2,
            "0 0 * * 7": 1,
            "5/20 * * * 0": 72,
        }.items():
            self.assertAlmostEqual(parse_cron(cron).runs_per_week, runs, msg=cron)
        self.assertAlmostEqual(parse_cron("0 9 1 * *").runs_per_week, 12 / 52, delta=0.02)

    def test_day_of_month_or_day_of_week(self) -> None:
        both = parse_cron("0 9 1 * mon").days
        self.assertEqual(both, parse_cron("0 9 1 * *").days | parse_cron("0 9 * * mon").days)

    def test_bad_lines(self) -> None:
        for cron in ("", "* * * *", "61 * * * *", "0 9 * * someday", "9-5 * * * *", "*/0 * * * *"):
            with self.subTest(cron=cron), self.assertRaises(ValueError):
                parse_cron(cron)


class FleetTests(unittest.TestCase):
    def fleet(self, *records: dict[str, object]) -> list[tuple[str, str]]:
        self.routines = self.load(records)
        return [(f.kind, f.who) for f in audit_fleet(self.routines, COUNT)]

    def load(self, records: object) -> list:  # type: ignore[type-arg]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.json"
            path.write_text(json.dumps(records), encoding="utf-8")
            return load_routines(path)

    def test_a_tidy_fleet_gets_one_line(self) -> None:
        found = self.fleet(
            {"bot": "a", "name": "queue", "cron": "0 9 * * *", "prompt": QUIET},
            {
                "bot": "b",
                "name": "report",
                "cron": "0 17 * * 5",
                "prompt": "Write the weekly release notes from merged work.",
            },
            {"bot": "c", "name": "mail", "event": "new message", "prompt": "Sort the message that arrived."},
        )
        self.assertEqual(found, [])
        self.assertEqual(fleet_report(self.routines, []).count("\n"), 1)

    def test_each_problem_is_named(self) -> None:
        found = self.fleet(
            {"bot": "a", "name": "poll", "every_minutes": 15, "prompt": QUIET},
            {"bot": "a", "name": "chatty", "cron": "0 9 * * *", "prompt": "Check the server and tell me how it is."},
            {"bot": "b", "name": "clock", "cron": "0 7 * * *", "prompt": "Current time: 07:00:12. Write the plan."},
            {"bot": "c", "name": "odd", "prompt": "Write a poem."},
        )
        self.assertEqual(
            set(found),
            {
                ("polling", "a/poll"),
                ("no quiet exit", "a/chatty"),
                ("volatile prompt", "b/clock"),
                ("unknown schedule", "c/odd"),
            },
        )

    def test_copies_and_collisions(self) -> None:
        found = self.fleet(
            {"bot": "a", "name": "one", "cron": "0 9 * * *", "prompt": QUIET},
            {"bot": "b", "name": "two", "cron": "0 12 * * *", "prompt": QUIET + " Thanks."},
            {"bot": "a", "name": "three", "cron": "0 9 * * 1-5", "prompt": "Write the standup agenda for the day."},
        )
        self.assertEqual(set(found), {("same job twice", "a/one and b/two"), ("start together", "a/one and a/three")})

    def test_disabled_routines_are_ignored(self) -> None:
        self.assertEqual(self.load([{"name": "x", "enabled": False, "cron": "bad"}]), [])

    def test_bad_files_name_the_routine(self) -> None:
        with self.assertRaisesRegex(ValueError, "routine 2"):
            self.load([{"cron": "0 9 * * *"}, {"cron": "nope"}])
        with self.assertRaises(ValueError):
            self.load({"routines": "none"})

    def test_values_of_the_wrong_type_name_the_routine(self) -> None:
        for record in ({"cron": 5}, {"cron": 0}, {"cron": ["0 9 * * *"]}, {"every_minutes": "15"}, {"every_minutes": True}):
            with self.subTest(record=record), self.assertRaisesRegex(ValueError, "routine 1: (cron|every_minutes) must be"):
                self.load([record])

    def test_yield_comes_from_transcripts(self) -> None:
        def run(n: int, reply: str) -> Session:
            return Session(
                str(n), "a", (Event("user", QUIET, n * 86400.0), Event("assistant", reply, n * 86400.0 + 5)), "queue"
            )

        sessions = [run(n, "Nothing new." if n % 4 else "Filed two failures and paged the owner.") for n in range(8)]
        evidence = gather_evidence(sessions, Pricing(GROK_4_7, COUNT))
        self.assertEqual((evidence["a/queue"].runs, evidence["a/queue"].empty), (8, 6))
        self.assertAlmostEqual(evidence["a/queue"].dollars_per_useful_run, evidence["a/queue"].dollars_per_run * 4)
        routines = self.load([{"bot": "a", "name": "queue", "cron": "0 9 * * *", "prompt": QUIET}])
        (finding,) = audit_fleet(routines, COUNT, evidence)
        self.assertIn("6 of 8 runs found nothing", finding.advice)

    def test_a_routine_that_never_found_anything(self) -> None:
        self.assertEqual(Evidence(5, 5, 0.01).dollars_per_useful_run, float("inf"))


if __name__ == "__main__":
    unittest.main()
