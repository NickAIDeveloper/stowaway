"""A digest that loses an error is worse than no digest. Most of these tests try to make it lose one."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import random  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import context_distiller  # noqa: E402
import fixtures  # noqa: E402
from context_distiller import audit, clean_lines, distill_log, is_outcome, locations, read_places, severity  # noqa: E402
from tokens import TokenCounter  # noqa: E402

COUNT = TokenCounter("estimate")
NOISE = [f"[{n}/400] Compiling src/module_{n}.c" for n in range(60)]


def digest(*lines: str) -> context_distiller.Distilled:
    """Digest these lines buried in the middle of routine build noise."""
    return distill_log("\n".join([*NOISE[:30], *lines, *NOISE[30:]]) + "\n", COUNT)


class LocationTests(unittest.TestCase):
    def test_common_tool_formats(self) -> None:
        for line, place in {
            "src/a.cpp:12:5: error: no": ("src/a.cpp", 12),
            "Assets/Move.cs(42,17): error CS0103: no": ("Assets/Move.cs", 42),
            '  File "/srv/app/run.py", line 9, in main': ("/srv/app/run.py", 9),
            "    at Tick (/app/src/loop.ts:88:3)": ("/app/src/loop.ts", 88),
            "error: unused variable x at src/a.cpp:7": ("src/a.cpp", 7),
            "C:\\game\\main.cpp(3): error C2065: x": ("C:\\game\\main.cpp", 3),
        }.items():
            with self.subTest(line=line):
                self.assertIn(place, locations(line))

    def test_folders_with_spaces(self) -> None:
        result = digest(
            *[f"Assets/My Scripts/Move.cs({n},1): error CS0103: The name 'spd' does not exist" for n in (4, 9, 30)]
        )
        self.assertTrue(result.changed, result.reason)
        self.assertLessEqual({("Assets/My Scripts/Move.cs", n) for n in (4, 9, 30)}, read_places(result.text))


class SeverityTests(unittest.TestCase):
    def test_reassuring_lines_are_not_problems(self) -> None:
        for line in ("0 errors, 0 warnings", "Build finished with 0 error(s)", "no errors found"):
            self.assertIsNone(severity(line), line)

    def test_real_problems_are(self) -> None:
        for line in (
            "ERROR: disk full",
            "a.py:3: error: bad type",
            "java.lang.NullPointerException: x",
            "FATAL: out of memory",
        ):
            self.assertEqual(severity(line), "error", line)
        self.assertEqual(severity("warning: unused import"), "warning")

    def test_a_summary_is_an_outcome(self) -> None:
        self.assertTrue(is_outcome("Build failed with 7 errors"))


class DigestTests(unittest.TestCase):
    def test_every_planted_fact_survives_for_many_seeds(self) -> None:
        for seed in range(8):
            log = fixtures.game_log(seed)
            result = distill_log(log.text, COUNT)
            self.assertTrue(result.changed, result.reason)
            places = read_places(result.text)
            for fact in log.facts:
                self.assertTrue(all(n in result.text for n in fact.needles), fact)
                if fact.place:
                    self.assertIn(fact.place, places)

    def test_one_error_at_forty_places_is_one_entry(self) -> None:
        result = digest(*[f"src/f{n % 4}.c:{n}: error: 'HP' undeclared" for n in range(1, 41)])
        self.assertEqual(result.text.count("undeclared"), 1)
        self.assertEqual(len([p for p in read_places(result.text) if p[0].startswith("src/f")]), 40)

    def test_different_names_stay_visible(self) -> None:
        result = digest(
            "a.c:1: error: 'alpha' undeclared", "a.c:2: error: 'beta' undeclared", "a.c:3: error: 'gamma' undeclared"
        )
        for name in ("alpha", "beta", "gamma"):
            self.assertIn(name, result.text)

    def test_a_python_traceback_keeps_its_message_and_frames(self) -> None:
        result = digest(
            "Traceback (most recent call last):",
            '  File "app/run.py", line 9, in main',
            "    tick()",
            '  File "app/loop.py", line 41, in tick',
            "    raise KeyError(name)",
            "KeyError: 'spawn'",
        )
        self.assertTrue(result.changed, result.reason)
        self.assertIn("KeyError", result.text)
        self.assertIn("spawn", result.text)
        self.assertLessEqual({("app/run.py", 9), ("app/loop.py", 41)}, read_places(result.text))

    def test_the_last_outcome_stands(self) -> None:
        result = digest("a.c:1: error: bad", "BUILD FAILED", "retrying", "BUILD SUCCESSFUL")
        self.assertLess(result.text.index("BUILD FAILED"), result.text.index("BUILD SUCCESSFUL"))

    def test_colour_codes_and_progress_bars_disappear(self) -> None:
        self.assertEqual(clean_lines("\x1b[31mred\x1b[0m\n10%\r50%\r100%\n"), ["red", "100%"])

    def test_a_coloured_error_is_still_an_error(self) -> None:
        self.assertIn("bad thing", digest("\x1b[1;31ma.c:1: error: bad thing\x1b[0m").text)

    def test_digest_is_deterministic(self) -> None:
        text = fixtures.game_log().text
        self.assertEqual(distill_log(text, COUNT), distill_log(text, COUNT))


class RefusalTests(unittest.TestCase):
    def assertUntouched(self, text: str) -> None:
        result = distill_log(text, COUNT)
        self.assertFalse(result.changed)
        self.assertEqual(result.text, text)
        self.assertEqual(result.reduction, 0.0)

    def test_prose_is_returned_untouched(self) -> None:
        self.assertUntouched((ROOT / "scripts" / "fare.py").read_text(encoding="utf-8"))
        rng = random.Random(3)
        words = [
            "harbour",
            "lantern",
            "cable",
            "mirror",
            "orchard",
            "engine",
            "velvet",
            "copper",
            "signal",
            "ferry",
            "marble",
            "thunder",
        ]
        self.assertUntouched("\n".join(" ".join(rng.choices(words, k=rng.randint(6, 14))) + "." for _ in range(60)))

    def test_a_table_of_unique_records_is_not_a_log(self) -> None:
        self.assertUntouched("\n".join(f"T{n} owner bot{n % 5} waits on T{n + 1}" for n in range(80)))

    def test_empty_and_tiny_inputs(self) -> None:
        for text in ("", "\n", "one line", "a\nb\nc\n", "\0\0"):
            self.assertUntouched(text)

    def test_a_failed_audit_returns_the_raw_log(self) -> None:
        text = fixtures.game_log().text
        with mock.patch.object(
            context_distiller, "_print_problem", lambda problem, twin=None: ["error: something broke"]
        ):
            result = distill_log(text, COUNT)
        self.assertFalse(result.changed)
        self.assertEqual(result.text, text)
        self.assertIn("audit failed", result.reason)

    def test_the_audit_notices_each_dropped_line(self) -> None:
        log = fixtures.game_log()
        result = distill_log(log.text, COUNT)
        raw, lines = clean_lines(log.text), result.text.splitlines()
        self.assertEqual(audit(raw, result.text), [])
        for index, line in enumerate(lines):
            if line.startswith("error"):
                self.assertTrue(audit(raw, "\n".join(lines[:index] + lines[index + 1 :])), line)

    def test_random_bytes_never_crash_or_grow(self) -> None:
        rng = random.Random(8)
        alphabet = "ab:/().\\ \n\r\t\x1b[0m'\"error warning 12\0é🎮"
        for _ in range(300):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 600)))
            result = distill_log(text, COUNT)
            self.assertLessEqual(result.tokens, result.raw_tokens)


class DocumentTests(unittest.TestCase):
    """Found by running the profiler on a real agent: listings and pages were folded as logs."""

    def test_pages_and_listings_are_left_alone(self) -> None:
        listing = "\n".join(f"-rw-r--r-- 1 dev dev {n * 317} Dec 26 22:{n:02}  file_{n}.md" for n in range(10, 50))
        source = "\n".join(f"{n:6}|    handle_error(error_{n})  # Error: retry" for n in range(1, 90))
        usage = "\n".join(f"- Bot {n}: {n}%\n  - Not from a routine: {n}%" for n in range(1, 30))
        for text in (listing, source, usage):
            with self.subTest(text=text[:40]):
                self.assertFalse(distill_log(text, COUNT).changed)

    def test_a_quiet_import_log_is_still_a_log(self) -> None:
        text = "\n".join(f"Importing Assets/Art/rock_{n}.png" for n in range(400)) + "\nBuild succeeded in 41 s"
        self.assertTrue(distill_log(text, COUNT).changed)


if __name__ == "__main__":
    unittest.main()
