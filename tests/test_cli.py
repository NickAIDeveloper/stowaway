"""End to end, through the command a bot would run."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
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

    def run_cli(
        self, *args: object, stdin: str = "", code: int = 0, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=self.folder,
            env={**os.environ, **(env or {})},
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

    def test_what_write_fixes_passes_check(self) -> None:
        lines = ["Current time: 09:41:07", "Run id: {{run_id}}", "**Queue depth:** 14", "14 jobs queued", ""]
        path = self.file("p.md", "\n".join(lines) + "Always run the tests first.\n" * 20)
        self.run_cli("lint-cache", path, "--check", code=1)
        self.run_cli("lint-cache", path, "--write")
        once = path.read_text(encoding="utf-8")
        self.run_cli("lint-cache", path, "--check")
        self.run_cli("lint-cache", path, "--write", "--check")
        self.assertEqual(path.read_text(encoding="utf-8"), once)
        table = self.file("t.md", "| Queue depth | 14 |\n" + "Always run the tests first.\n" * 20)
        self.run_cli("lint-cache", table, "--write")
        self.assertIn("--write leaves it here: a table row", self.run_cli("lint-cache", table, "--check", code=1).stdout)

    def lint_pipe(self, data: bytes, *options: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([sys.executable, str(CLI), "lint-cache", "-", *options], input=data, capture_output=True)

    def test_a_pipe_gets_back_the_prompt_and_nothing_else(self) -> None:
        body = b"Always run the tests first.\n" * 20
        for text in (b"Queue depth: 14\n" + body, b"\xef\xbb\xbf" + (b"Queue depth: 14\n" + body).replace(b"\n", b"\r\n")):
            done = self.lint_pipe(text, "--write")
            path = self.folder / "same.md"
            path.write_bytes(text)
            self.run_cli("lint-cache", path, "--write")
            self.assertEqual((done.returncode, done.stdout), (0, path.read_bytes()))
            self.assertIn(b"cache stability", done.stderr)
            self.assertNotIn(b"cache stability", done.stdout)
            self.assertEqual(self.lint_pipe(done.stdout, "--check").returncode, 0)
        self.assertEqual(self.lint_pipe(body, "--write").stdout, body)  # nothing to fix, so nothing is lost
        refused = self.lint_pipe(b"caf\xe9\n" + body, "--write")
        self.assertEqual((refused.returncode, refused.stdout), (2, b""))
        self.assertIn(b"cache stability", self.lint_pipe(body).stdout)

    def test_utf16_is_refused_and_not_called_stable(self) -> None:
        path = self.folder / "wide.md"
        path.write_bytes("Current time: 09:41:07\n".encode("utf-16"))
        self.assertIn("UTF-16", self.run_cli("lint-cache", path, "--check", code=2).stderr)

    def test_version(self) -> None:
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        version = re.search(r'^version = "(.+)"$', project, re.MULTILINE)
        assert version is not None
        self.assertEqual(self.run_cli("--version").stdout, f"stowaway {version[1]}\n")

    def test_the_fleet_file_with_a_number_for_a_cron(self) -> None:
        done = self.run_cli("fleet", self.file("r.json", '[{"bot": "a", "name": "b", "cron": 5}]'), code=2)
        self.assertIn("routine 1: cron must be text", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_surface_counts_one_session_saved_as_three_pages(self) -> None:
        tools = self.file("t.json", json.dumps([{"name": f"t{n}", "description": "Does it. " + "more " * 200} for n in range(9)]))
        (self.folder / "pages").mkdir()
        for page in range(3):
            messages = [
                {"role": "assistant", "position": page * 5 + n, "content": [{"type": "tool_use", "name": "t0", "input": {}}]}
                for n in range(5)
            ]
            self.file(f"pages/{page}.json", json.dumps({"label": 'agent "A" (id)', "messages": messages}))
        self.file("pages/quiet.jsonl", '{"session": "q", "agent": "A", "kind": "user", "text": "hi"}\n{"kind": "odd"}')
        self.file("pages/README.md", "## System requirements\n\nPython.\n")
        done = self.run_cli("surface", tools, "--transcripts", self.folder / "pages")
        self.assertIn("Only 1 session observed", done.stdout)
        self.assertNotIn("defer t/t0:", done.stdout)
        for note in ("1 transcripts without a reply", "1 records were not understood", "1 Markdown files"):
            self.assertIn(note, done.stderr)

    def test_a_long_log_does_not_lose_its_ending(self) -> None:
        routine = [f"2026-12-27 10:{n // 60:02}:{n % 60:02} INFO request {n} served in {n % 90} ms" for n in range(600)]
        once = [f"INFO {name} ready" for name in "alpha bravo delta echo golf hotel india juliet kilo".split()]
        failures = ["pod/api-7f OOMKilled", "Request timeout after 30000ms calling payments", "Connection reset by peer"]
        failures += ["checksum mismatch for wheel numpy", "certificate has expired", "permission rejected by policy"]
        failures += ["assert x == 4", "Test suite did not pass"]
        log = self.file("ci.log", "\n".join([*routine, *once, *failures]) + "\n")
        done = self.run_cli("distill-logs", log)
        for line in failures:
            self.assertIn(line, done.stdout)
        self.assertIn("audit passed for recognised failures; 1 other lines in 1 shapes not shown", done.stderr)

    def test_lint_write_keeps_mode_and_line_endings(self) -> None:
        lines = ["Current time: 09:41:07", *["Always run the caf\u00e9 tests first."] * 20, ""]
        for ending in ("\r\n", "\n", "\r"):
            for mark in ("", "\ufeff"):
                with self.subTest(ending=ending, mark=mark):
                    path = self.folder / "p.md"
                    path.write_bytes((mark + ending.join(lines)).encode())
                    path.chmod(0o644)
                    self.run_cli("lint-cache", path, "--write")
                    text = path.read_bytes().decode()
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
                    self.assertTrue(text.startswith(mark + "Always run the caf\u00e9"))
                    self.assertIn("09:41:07", text)
                    self.assertEqual(set(re.findall(r"\r\n|\r|\n", text)), {ending})

    def test_lint_write_refuses_what_it_would_damage(self) -> None:
        body = b"Current time: 09:41:07\n" + b"Always run the tests first.\n" * 20
        for name, raw in {
            "latin": body + b"caf\xe9\n",
            "binary": b"\x00\xff\xfe" + body,
            "mixed": body + b"x\r\n",
        }.items():
            with self.subTest(name=name):
                path = self.folder / name
                path.write_bytes(raw)
                self.assertIn("nothing was written", self.run_cli("lint-cache", path, "--write", code=2).stderr)
                self.assertEqual(path.read_bytes(), raw)
        real, link = self.folder / "real.md", self.folder / "link.md"
        real.write_bytes(body)
        link.symlink_to(real)
        self.assertIn("symlink", self.run_cli("lint-cache", link, "--write", code=2).stderr)
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_bytes(), body)
        self.run_cli("lint-cache", link)  # reading through a link is fine

    def test_the_installed_layout_runs(self) -> None:
        # What pip does with pyproject.toml: the scripts folder becomes the package "stowaway".
        shutil.copytree(ROOT / "scripts", self.folder / "stowaway", ignore=shutil.ignore_patterns("__pycache__"))
        code = "import sys; from stowaway.entry import main; sys.exit(main())"
        for arguments, expected in ((["--help"], 0), (["benchmark", "--check"], 2)):
            done = subprocess.run(
                [sys.executable, "-c", code, *arguments], cwd=self.folder, capture_output=True, text=True
            )
            self.assertEqual(done.returncode, expected, done.stderr)
        self.assertIn("clone", done.stderr)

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
        for bad in ("nan", "inf"):
            self.assertIn("finite", self.run_cli("route", "budget", "--budget", bad, "a:1:1", code=2).stderr)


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
        done = self.run_cli("handoff", "receive", "-", "--hold", "h", stdin=envelope, code=3)
        self.assertIn("--keyframe", done.stderr)
        self.run_cli(
            "handoff", "receive", "-", "--hold", "h", stdin=self.send({"a": 2, "pad": "z" * 900}, "--keyframe")
        )

    def test_a_skipped_update_is_never_called_verified(self) -> None:
        pad = {f"k{n}": f"value number {n}" for n in range(30)}
        first, skipped, last = (self.send({**pad, "a": a, "b": b}) for a, b in ((1, 1), (2, 1), (2, 2)))
        receive = ("handoff", "receive", "-", "--hold", "h")
        held = self.run_cli(*receive, stdin=first).stdout
        self.assertIn("verified", held)

        stopped = self.run_cli(*receive, stdin=last, code=3)
        self.assertEqual(stopped.stdout, "")
        self.assertNotIn("verified", stopped.stderr)
        self.assertIn("1 change at '/b'", stopped.stderr)
        self.assertEqual(self.run_cli(*receive, stdin=first).stdout, held)  # nothing was saved

        merged = self.run_cli(*receive, "--merge", stdin=last, code=3)
        self.assertNotIn("verified", merged.stdout + merged.stderr)
        self.assertIn("does NOT match", merged.stdout)
        self.assertNotIn(json.loads(last)["next"], merged.stdout)
        keyframe = self.send({**pad, "a": 2, "b": 2}, "--keyframe")
        self.assertIn(f"{json.loads(last)['next']} verified", self.run_cli(*receive, stdin=keyframe).stdout)

    def test_receiving_the_skipped_update_catches_up(self) -> None:
        pad = {f"k{n}": f"value number {n}" for n in range(30)}
        envelopes = [self.send({**pad, "a": n}) for n in range(3)]
        receive = ("handoff", "receive", "-", "--hold", "h")
        self.run_cli(*receive, stdin=envelopes[0])
        self.run_cli(*receive, stdin=envelopes[2], code=3)
        for envelope in envelopes[1:]:
            self.assertIn("verified", self.run_cli(*receive, stdin=envelope).stdout)

    def test_bad_json_and_bad_hashes(self) -> None:
        self.run_cli("handoff", "send", "-", stdin="{nope", code=2)
        self.run_cli("handoff", "open", "../../etc/passwd", code=2)
        self.run_cli("handoff", "send", "-", "--channel", "../x", stdin="{}", code=2)


class BenchmarkTests(CliCase):
    def test_recorded_results_reproduce(self) -> None:
        done = self.run_cli("benchmark", "--check", "--estimate-only")
        self.assertIn("reproduced: estimate", done.stdout)
        self.assertIn("Not checked: tiktoken", done.stdout)

    def test_a_check_without_tiktoken_fails_instead_of_skipping(self) -> None:
        self.file("tiktoken.py", "raise ImportError('hidden for this test')\n")
        done = self.run_cli("benchmark", "--check", code=1, env={"PYTHONPATH": str(self.folder)})
        self.assertNotIn("reproduced", done.stdout)
        self.assertIn("--estimate-only", done.stderr)


if __name__ == "__main__":
    unittest.main()
