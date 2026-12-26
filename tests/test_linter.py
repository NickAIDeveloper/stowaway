"""Catch what breaks a prompt cache, without crying wolf over what does not."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import random  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402

import fixtures  # noqa: E402
import cache_linter  # noqa: E402
from cache_linter import LIVE_HEADING, common_prefix, compare, lint, repartition  # noqa: E402
from tokens import TokenCounter  # noqa: E402

COUNT = TokenCounter("estimate")
BODY = "\n".join(f"- Rule {name}: check the thing before you ship it." for name in ("one", "two", "three", "four"))


class RuleTests(unittest.TestCase):
    def test_volatile_text_is_found(self) -> None:
        for line, rule in {
            "Current time: 09:41:07": "clock",
            "Generated at 2026-12-26T09:41:07Z": "clock",
            "Today is 2026-12-26": "live date",
            "Now: {{ current_time }}": "template slot",
            "Run id: 8f3a21": "run id",
            "Unread messages: 14": "counter",
            "Scratch: /tmp/work-8812/out.txt": "temporary path",
        }.items():
            with self.subTest(line=line):
                self.assertIn(rule, [f.rule for f in lint(f"{line}\n{BODY}\n", COUNT).findings])

    def test_stable_text_is_left_alone(self) -> None:
        for line in (
            "Released on 2024-03-01.",
            "Standup is at 09:30 every day.",
            "Retry limit: 3",
            "Max open files: 512",
            "Use port 8080.",
            "Step 3 is the build.",
            "Token budget: 4000",
        ):
            with self.subTest(line=line):
                self.assertEqual(lint(f"{line}\n{BODY}\n", COUNT).findings, [])

    def test_live_queue_and_backlog_counts_are_found(self) -> None:
        for line in (
            "Queue depth: 14 items waiting",
            "Jobs in queue: 3",
            "Backlog: 12",
            "Queue size = 2",
            "Items waiting: 5",
            "Tasks on the backlog: 8",
            "Job count: 4",
            "- Queue: 5",
        ):
            with self.subTest(line=line):
                self.assertIn("counter", [f.rule for f in lint(f"{line}\n{BODY}\n", COUNT).findings])

    def test_queue_counts_move_off_the_top(self) -> None:
        for queue in ("Queue depth: 14 items waiting", "Jobs in queue: 3"):
            text = f"Current time: 2026-12-27 07:30:00\nRun id: {{{{run_id}}}}\n{queue}\n\n{BODY}\n"
            moved = repartition(text).splitlines()
            live = moved.index(LIVE_HEADING)
            self.assertNotIn(queue, moved[:live])
            self.assertTrue(any(queue in line for line in moved[live:]))
            self.assertEqual(next(line for line in moved if line), "- Rule one: check the thing before you ship it.")

    def test_queue_words_in_prose_are_not_counts(self) -> None:
        for line in (
            "Use 3 steps",
            "Queue the jobs before Friday.",
            "Check the queue for items that need a decision.",
            "Read the queue documentation: 3 sections describe retries.",
            "The backlog is described in section: 2 of the guide.",
            "Queue handling: 1 worker per shard.",
            "Max queue depth: 100",
            "Queue depth limit: 50",
        ):
            with self.subTest(line=line):
                self.assertEqual(lint(f"{line}\n{BODY}\n", COUNT).findings, [])

    def test_a_hostile_queue_line_takes_no_time(self) -> None:
        rule = next(rule for rule in cache_linter.RULES if rule.why.startswith("a live queue"))
        for size in (32_000, 64_000):
            for line in (
                "queue " * (size // 6),
                "jobs in queue " * (size // 14),
                "items waiting" + ": " * ((size - 13) // 2),
                "backlog" + " " * size + ":1",
                "queue depth" + "\t" * size,
            ):
                started = time.perf_counter()
                rule.pattern.search(line)
                self.assertLess(time.perf_counter() - started, 0.05, line[:14])

    def test_template_slots_are_still_found(self) -> None:
        for slot in ("{{now}}", "{{ user.session_id }}", "{{   run-date   }}", "$(date +%s)"):
            self.assertIn("template slot", [f.rule for f in lint(f"Value {slot}\n{BODY}\n", COUNT).findings], slot)
        self.assertEqual(lint("Hello {{ name }}\n" + BODY, COUNT).findings, [])

    def test_a_hostile_line_takes_no_time(self) -> None:
        for size in (8_000, 32_000, 64_000):
            for line in (
                "{{" + " " * size + "now",
                "{{" + "now " * (size // 4),
                "$(date" * (size // 6),
                "/tmp/" * (size // 5),
            ):
                started = time.perf_counter()
                lint(line, COUNT)
                # It took 51.7 s for 8,000 characters. A tenth of a second is ample now, so allow for slow machines.
                self.assertLess(time.perf_counter() - started, 1, line[:12])

    def test_position_decides_the_damage(self) -> None:
        early, late = lint(f"Current time: 09:41\n{BODY}\n", COUNT), lint(f"{BODY}\nCurrent time: 09:41\n", COUNT)
        self.assertLess(early.stability, 0.1)
        self.assertGreater(late.stability, 0.7)
        self.assertGreater(early.findings[0].tokens_behind, late.findings[0].tokens_behind)

    def test_empty_text_is_stable(self) -> None:
        self.assertEqual(lint("", COUNT).stability, 1.0)


class RewriteTests(unittest.TestCase):
    def test_moves_volatile_lines_and_loses_nothing(self) -> None:
        text = fixtures.routine_prompt(3)
        moved = repartition(text)
        self.assertGreater(lint(moved, COUNT).stability, lint(text, COUNT).stability)
        for line in filter(None, map(str.strip, text.splitlines())):
            self.assertIn(line.lstrip("-* "), moved)

    def test_is_idempotent(self) -> None:
        once = repartition(fixtures.routine_prompt(3))
        self.assertEqual(repartition(once), once)

    def test_front_matter_and_code_stay_put(self) -> None:
        text = f"---\nname: x\nrun_id: 8f3a21\n---\n{BODY}\n~~~\nCurrent time: 09:41:07\n~~~\n".replace("~~~", "```")
        self.assertEqual(repartition(text), text)
        self.assertNotIn(LIVE_HEADING, repartition(text))

    def test_stable_text_is_byte_identical(self) -> None:
        self.assertEqual(repartition(BODY), BODY)


class CompareTests(unittest.TestCase):
    def test_common_prefix_matches_a_plain_loop(self) -> None:
        rng = random.Random(5)
        for _ in range(500):
            a = "".join(rng.choice("ab") for _ in range(rng.randint(0, 30)))
            b = "".join(rng.choice("ab") for _ in range(rng.randint(0, 30)))
            expected = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
            self.assertEqual(common_prefix(a, b), expected)

    def test_reports_the_first_line_that_moved(self) -> None:
        gap = compare("a\nb\nc\n", "a\nX\nc\n", COUNT)
        assert gap is not None
        self.assertEqual((gap.line, gap.before, gap.after), (2, "b", "X"))
        self.assertIsNone(compare("same", "same", COUNT))


if __name__ == "__main__":
    unittest.main()
