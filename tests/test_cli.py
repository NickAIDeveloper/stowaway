"""End to end, through the command a bot would run."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402

import fixtures  # noqa: E402

CLI = ROOT / "scripts" / "cli.py"


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def run_cli(self, *args: object, stdin: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=self.folder,
        )
        self.assertEqual(done.returncode, code, done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def file(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path


class CommandTests(CliCase):
    def test_help_lists_every_command(self) -> None:
        text = self.run_cli("--help").stdout
        for name in (
            "triage",
            "fleet",
            "surface",
            "profile",
            "lint-cache",
            "distill-logs",
            "distill-manifest",
            "handoff",
            "route",
            "benchmark",
        ):
            self.assertIn(name, text)

    def test_profile_text_and_json(self) -> None:
        path = self.file("t.jsonl", "\n".join(json.dumps(e) for e in fixtures.team_transcript()))
        self.assertIn("Fixes, largest first", self.run_cli("profile", path).stdout)
        data = json.loads(self.run_cli("profile", path, "--json").stdout)
        self.assertGreater(data["reduction"], 0.5)
        self.assertAlmostEqual(sum(o["share"] for o in data["origins"]), 1.0, places=6)

    def test_profile_against_a_saved_baseline(self) -> None:
        path = self.file("t.jsonl", "\n".join(json.dumps(e) for e in fixtures.team_transcript()))
        self.run_cli("profile", path, "--save", "week1.json")
        self.assertIn("unchanged", self.run_cli("profile", path, "--baseline", "week1.json").stdout)
        self.run_cli("profile", path, "--baseline", self.file("bad.json", "{}"), code=2)

    def test_triage_fleet_and_surface(self) -> None:
        self.assertIn("Builder", self.run_cli("triage", stdin="- Builder: 70%\n- Tester: 5%\n").stdout)
        self.run_cli("triage", stdin="no rows", code=2)
        fleet = [{"bot": "a", "name": "p", "every_minutes": 10, "prompt": "Check the queue."}]
        self.assertIn("polling", self.run_cli("fleet", self.file("r.json", json.dumps(fleet))).stdout)
        self.run_cli("fleet", self.file("r2.json", '{"x": 1}'), code=2)
        catalog = self.file("tools.json", json.dumps(fixtures.tool_world().catalog))
        self.assertIn("72 tools", self.run_cli("surface", catalog).stdout)
        self.assertIn("byte-identical", self.run_cli("surface", catalog, "--against", catalog).stdout)
        self.run_cli("surface", self.file("none.json", "[]"), code=2)

    def test_profile_bad_input(self) -> None:
        self.run_cli("profile", "missing.jsonl", code=2)
        self.run_cli("profile", self.file("x.jsonl", "{no"), code=2)
        self.run_cli("profile", self.file("e.jsonl", ""), code=2)
        self.run_cli("profile", self.file("p.jsonl", '{"role":"user","content":"x"}'), "--hit", 9, code=2)

    def test_lint_check_write_and_against(self) -> None:
        path = self.file("p.md", "Current time: 09:41:07\n" + "Always run the tests first.\n" * 20)
        self.run_cli("lint-cache", path, "--check", code=1)
        self.run_cli("lint-cache", path, "--write")
        self.assertTrue(path.read_text(encoding="utf-8").startswith("Always"))
        same = self.file("q.md", path.read_text(encoding="utf-8"))
        self.assertIn("byte-identical", self.run_cli("lint-cache", path, "--against", same).stdout)

    def test_logs_from_a_pipe_can_be_reopened(self) -> None:
        log = fixtures.game_log().text
        done = self.run_cli("distill-logs", "--hold", "hold", stdin=log)
        self.assertLess(len(done.stdout), len(log) / 20)
        (raw,) = (p for p in (self.folder / "hold" / "cargo").rglob("*") if p.is_file())
        self.assertIn(raw.name, done.stdout)
        self.assertEqual(
            self.run_cli("handoff", "open", raw.name, "--hold", "hold").stdout.rstrip("\n"), log.rstrip("\n")
        )

    def test_manifest_fits_its_budget(self) -> None:
        project = self.folder / "game"
        project.mkdir()
        truth = fixtures.game_project(project)
        self.assertIn(
            "ApplyHealthSystem",
            self.run_cli("distill-manifest", project, "--focus", truth.focus, "--budget", 4000).stdout,
        )
        self.run_cli("distill-manifest", project, "--focus", "nope.cs", code=2)

    def test_route_answers(self) -> None:
        self.assertIn(
            "40.0", self.run_cli("route", "evict", "--removed", 3000, "--digest", 0, "--suffix", 40000).stdout
        )
        self.assertIn(
            "ship", self.run_cli("route", "ship", "--body", 600, "--calls", 1, "--open-probability", 0.9).stdout
        )
        self.assertRegex(
            self.run_cli(
                "route", "delegate", "--hub-context", 9000, "--calls-after", 2, "--work-calls", 2, "--raw-output", 800
            ).stdout,
            "inline",
        )
        self.assertIn(
            "do not start", self.run_cli("route", "budget", "--budget", 4000, "fix:10:5000", "polish:0.001:5000").stdout
        )
        self.run_cli("route", "budget", "--budget", 10, "oops", code=2)


class HandoffTests(CliCase):
    def send(self, state: object, *more: object) -> str:
        return self.run_cli("handoff", "send", self.file("state.json", json.dumps(state)), "--hold", "h", *more).stdout

    def test_a_long_conversation_between_two_bots(self) -> None:
        for number, state in enumerate(fixtures.refactor_states()):
            envelope = self.send(state)
            self.assertEqual(json.loads(envelope)["kind"], "keyframe" if number == 0 else "delta")
            self.run_cli("handoff", "receive", self.file("e.json", envelope), "--hold", "h")
        got = self.run_cli("handoff", "receive", "e.json", "--hold", "h", "--full").stdout
        self.assertEqual(json.loads(got).keys(), json.loads(json.dumps(state)).keys())

    def test_a_receiver_without_the_base_is_told_what_to_do(self) -> None:
        self.send({"a": 1, "pad": "z" * 900})
        envelope = self.send({"a": 2, "pad": "z" * 900})
        done = self.run_cli("handoff", "receive", "-", "--hold", "h", stdin=envelope, code=1)
        self.assertIn("--keyframe", done.stderr)
        self.run_cli(
            "handoff", "receive", "-", "--hold", "h", stdin=self.send({"a": 2, "pad": "z" * 900}, "--keyframe")
        )

    def test_bad_json_and_bad_hashes(self) -> None:
        self.run_cli("handoff", "send", "-", stdin="{nope", code=2)
        self.run_cli("handoff", "open", "../../etc/passwd", code=2)
        self.run_cli("handoff", "send", "-", "--channel", "../x", stdin="{}", code=2)


class BenchmarkTests(CliCase):
    def test_recorded_results_reproduce(self) -> None:
        self.assertIn("reproduced", self.run_cli("benchmark", "--check").stdout)


if __name__ == "__main__":
    unittest.main()
