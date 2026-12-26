"""A digest that loses an error is worse than no digest. Most of these tests try to make it lose one."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import random  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

import context_distiller  # noqa: E402
import fixtures  # noqa: E402
from alarms import alarm  # noqa: E402
from context_distiller import audit, clean_lines, distill_log, is_outcome, level_of, locations, read_places, severity  # noqa: E402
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


# Each of these was lost by the first version, which still said "audit passed".
LOST_BEFORE = (
    "/usr/bin/ld: player.o: undefined reference to ~Player::Spawn()'".replace("~", chr(96)),
    "CRITICAL: save file corrupted at slot nine",
    "Segmentation fault (core dumped)",
    "src/a.c:12: error: expected 0 errors, got three",
    "ERROR 3 suites broke in Physics, 0 warnings",
    "npm ERR! code ELIFECYCLE",
)
TROUBLE = (
    *LOST_BEFORE,
    "FATAL: could not bind port",
    "ld: symbol(s) not found for architecture arm64",
    "collect2: ld returned 1 exit status",
    "main.obj : unresolved external symbol _spawn",
    "Thread 1 received SIGSEGV",
    "AssertionError: hp is negative",
    "panic: runtime error: index out of range [5]",
    "thread 'main' panicked at src/main.rs:4:5",
    "Process exited with code 139",
    "exit status 2",
    "Exit code: 0xC0000005",
    "make: *** [Makefile:12: all] Aborted",
    "Killed process 4121 (game) total-vm:9000kB",
    "Unhandled exception. System.IO.IOException",
    "An unexpected error.",
    "bash: gradlew: command not found",
    "open /srv/data: permission denied",
    "--- FAIL: TestSpawn (0.02s)",
    "not ok 4 - spawns a player",
    "worker 0 failed",
    "connect failed: 0 bytes read",
    "ERROR: 0 tests collected",
    "error-page.tsx written, then error: disk full",
    "ERROR: build failed: missing key",
    "tests failed to compile, 0 errors reported",
    "E0102 10:11:12.000001 7 main.cc:9] lost the disk",
    "01-02 10:11:12.123  1702  2395 E Activity: lost the window",
    "last_error=139",
    "Module not found: Can't resolve './hud'",
    "read ECONNRESET",
    "Program terminated with signal SIGTRAP",
    "Test run: 1 test errored",
    "AddressSanitizer: heap-use-after-free on address 0x6020",
)
FINE = (
    "0 errors, 0 warnings",
    "Compiled with 0 warnings and 0 errors.",
    "no errors found",
    "errors: 0, warnings: 0",
    "Failures: 0 Errors: 0",
    "error=0 dropped=0",
    "0 error(s), 0 warning(s)",
    "12 passed, 0 failed",
    "Compiling src/error_handler.c",
    "bundled error-page.tsx in 4 ms",
    "GET /srv/www/error/index 200",
    "Process exited with code 0",
    "mirror synced",
)


class DetectorTests(unittest.TestCase):
    def test_each_detector_alone_recognises_what_was_lost(self) -> None:
        for line in LOST_BEFORE:
            with self.subTest(line=line):
                self.assertEqual(severity(line), "error")
                self.assertTrue(alarm(line))

    def test_trouble_is_never_filed_as_routine(self) -> None:
        for line in TROUBLE:
            with self.subTest(line=line):
                self.assertTrue(alarm(line))
                self.assertTrue(level_of(line) or is_outcome(line))
                self.assertIn(line.split(" E ")[-1], digest(line).text)

    def test_a_zero_count_never_excuses_trouble_on_the_same_line(self) -> None:
        for trouble in (
            "ERROR disk full",
            "CRITICAL disk full",
            "a.c:3: error: bad",
            "warning: unused x",
            "Segmentation fault",
        ):
            for zero in ("0 errors", "0 warnings", "no failures", "errors: 0", "0 failed", "failed=0"):
                for line in (f"{trouble}, {zero}", f"{zero}, {trouble}"):
                    with self.subTest(line=line):
                        self.assertTrue(severity(line))
                        self.assertTrue(alarm(line))

    def test_counts_of_nothing_and_file_names_are_routine(self) -> None:
        for line in FINE:
            with self.subTest(line=line):
                self.assertIsNone(severity(line))
                self.assertFalse(alarm(line))


class DigestTests(unittest.TestCase):
    def test_the_reviewers_log_keeps_every_planted_failure(self) -> None:
        noise = [f"12:00:{n % 60:02} INFO loading asset {n}" for n in range(400)]
        noise += [f"12:01:0{n} INFO stage {letter * 6} step {n}" for letter in "abcdefghijkl" for n in range(5)]
        noise += [f"12:02:0{n} INFO unique {letter * 6} event" for n, letter in enumerate("mnopqrstuv")]
        planted = [f"12:03:0{n} {line}" for n, line in enumerate(LOST_BEFORE)]
        result = distill_log("\n".join(noise + planted) + "\n", COUNT)
        self.assertTrue(result.changed, result.reason)
        for line in LOST_BEFORE:
            self.assertIn(line, result.text)

    def test_every_failed_outcome_is_shown(self) -> None:
        failed = [f"suite {name} tests failed" for name in ("physics", "audio", "network")]
        result = digest(*failed, *[f"suite s{n} tests passed" for n in range(30)])
        self.assertTrue(result.changed, result.reason)
        for line in failed:
            self.assertIn(line, result.text)

    def test_an_error_drawn_over_by_a_progress_bar_is_kept(self) -> None:
        self.assertIn("ERROR disk full", digest("10%\rERROR disk full\r100%").text)

    def test_a_long_line_cannot_hide_trouble_or_hang(self) -> None:
        for body in ("a", "error/", "error-", "0a", "test ", "a.", " "):
            started = time.perf_counter()
            digest((body * 32_000)[:32_000])
            self.assertLess(time.perf_counter() - started, 2, body)
        result = digest("x" * 5000 + " ERROR disk full")
        self.assertFalse(result.changed)
        self.assertIn("too long", result.reason)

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

    def test_the_audit_does_not_trust_the_code_it_checks(self) -> None:
        # Blind every pattern the digest is built from. The audit still has to notice.
        text = "\n".join([*NOISE, *LOST_BEFORE, *NOISE])
        with mock.patch.object(context_distiller, "level_of", lambda line: None):
            result = distill_log(text, COUNT)
        self.assertFalse(result.changed)
        self.assertIn("audit failed", result.reason)
        with mock.patch.object(context_distiller, "severity", lambda line: None):
            result = distill_log(text, COUNT)
        self.assertTrue(result.changed, result.reason)
        for line in LOST_BEFORE:
            self.assertIn(line, result.text)

    def test_the_detectors_share_no_code(self) -> None:
        source = (ROOT / "scripts" / "alarms.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(?:from|import) (?!__future__|re\b|typing)")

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


# How production systems say that they broke. Each is one line that no routine log should contain.
PRODUCTION_FAILURES = """
pod/api-7f OOMKilled
Killed
Memory cgroup out of memory: Killed process 4121 (java)
java.lang.OutOfMemoryError: Java heap space
Request timeout after 30000ms calling payments
upstream timed out while reading response header
Gateway timeout
context deadline exceeded
rpc error: code = DeadlineExceeded desc = stream closed
Back-off restarting failed container
pod/web-1 CrashLoopBackOff
pod/web-2 ImagePullBackOff
Connection reset by peer
connect ETIMEDOUT 10.0.0.4:5432
read ECONNRESET
connect ECONNREFUSED 127.0.0.1:6379
socket hang up
write: broken pipe
upstream replied 502 Bad Gateway
upstream replied 503 Service Unavailable
upstream replied 504 Gateway Timeout
GET /pay HTTP/1.1" 503 312
health probe got status code 500
Segmentation fault (core dumped)
checksum mismatch for wheel numpy
certificate has expired
permission rejected by policy
assert x == 4
Test suite did not pass
node worker-3 unreachable
readiness probe: container unhealthy
Too many open files
disk quota exceeded
""".strip().splitlines()


class ProductionFailureTests(unittest.TestCase):
    ROUTINE = [f"2026-12-27 10:{n // 60:02}:{n % 60:02} INFO request {n} served in {n % 90} ms" for n in range(600)]
    ONCE = [f"INFO {what} started" for what in "alpha bravo delta echo foxtrot golf hotel india juliet".split()]

    def test_the_word_list_knows_each_one(self) -> None:
        for line in PRODUCTION_FAILURES:
            with self.subTest(line=line):
                self.assertTrue(alarm(line))

    def test_each_one_survives_at_the_end_of_a_long_log(self) -> None:
        result = distill_log("\n".join([*self.ROUTINE, *self.ONCE, *PRODUCTION_FAILURES]) + "\n", COUNT)
        self.assertTrue(result.changed, result.reason)
        for line in PRODUCTION_FAILURES:
            with self.subTest(line=line):
                self.assertIn(line, result.text)

    def test_the_audit_refuses_a_digest_that_lost_one(self) -> None:
        for line in PRODUCTION_FAILURES:
            with self.subTest(line=line):
                self.assertTrue(audit([*self.ROUTINE, line], "[log digest] nothing to see\n"))

    def test_settings_and_counts_of_nothing_are_not_failures(self) -> None:
        for line in (
            "timeout: 30",
            "connection timeout = 30s",
            '"timeout": 30,',
            "running with --timeout 30",
            "request-timeout-seconds set",
            "0 timeouts",
            "finished with no timeout",
            "GET /pay HTTP/1.1\" 200 312",
            "health probe got status code 200",
            "timeout set to 5 minutes",
        ):
            with self.subTest(line=line):
                self.assertFalse(alarm(line))

    def test_the_verdict_says_what_was_not_shown(self) -> None:
        odd = [f"INFO the {word} zorbled its frobnicator" for word in "red blue green pink grey gold teal".split()]
        result = distill_log("\n".join([*self.ROUTINE, *self.ONCE, *odd]) + "\n", COUNT)
        self.assertEqual(result.reason, "audit passed for recognised failures; 8 other lines in 8 shapes not shown")
        shown = distill_log("\n".join(self.ROUTINE) + "\n", COUNT)
        self.assertEqual(shown.reason, "audit passed for recognised failures")

    def test_a_level_word_is_not_part_of_the_path(self) -> None:
        self.assertEqual(locations("ERROR src/f0.ts:12 bad thing"), [("src/f0.ts", 12)])
        self.assertEqual(locations("Assets/My Scripts/Foo.cs(3,4): error"), [("Assets/My Scripts/Foo.cs", 3)])

    def test_many_distinct_errors_scale(self) -> None:
        rng = random.Random(4)
        word = lambda: "".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=9))  # noqa: E731
        lines = [f"ERROR src/{word()}.ts:{n}: {word()} rejected '{word()}'" for n in range(1, 4001)]
        started = time.perf_counter()
        result = distill_log("\n".join([*lines, *lines]) + "\n", COUNT)
        self.assertTrue(result.changed, result.reason)
        self.assertLess(time.perf_counter() - started, 20)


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
