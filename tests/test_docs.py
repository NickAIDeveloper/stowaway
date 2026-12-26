"""Docs drift. These checks keep every command, link and claim in them tied to the code."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import unittest  # noqa: E402

from cache_linter import lint  # noqa: E402
from cli import build_parser  # noqa: E402
from tokens import TokenCounter  # noqa: E402

PAGES = sorted([*ROOT.glob("*.md"), *ROOT.glob("bot/*.md"), *ROOT.glob("benchmarks/*.md")])
COUNT = TokenCounter("estimate")
PRIVATE = {
    "a path on someone's computer": r"/(?:home|Users|mnt)/\w|[A-Z]:\\Users\\\w",
    "a project in a private workspace": r"/workspace/(?!stowaway(?![\w-]))\w",
    "an email address": r"\w@(?!stowaway\.invalid)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b",
    "a key": r"sk-(?:proj|ant|live)|-{5}BEGIN|gh[pousr]_\w{30}|AKIA[0-9A-Z]{16}|xox[bap]-\w",
    "an internal id": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
}
SKIPPED = {".git", "__pycache__", "build", "dist", ".stowaway", ".mypy_cache", ".ruff_cache"}


def _published() -> list[tuple[Path, str]]:
    """Every text file a reader of the repository would get."""
    files = [p for p in ROOT.rglob("*") if p.is_file() and not SKIPPED & set(p.relative_to(ROOT).parts)]
    names = {".md", ".py", ".json", ".toml", ".yml", ""}
    return [(p, p.read_text(encoding="utf-8")) for p in sorted(files) if p.suffix in names]


class DocsTests(unittest.TestCase):
    def test_relative_links_resolve(self) -> None:
        for page in PAGES:
            for target in re.findall(r"\]\((?!https?:|#)([^)#]+)", page.read_text(encoding="utf-8")):
                self.assertTrue((page.parent / target).exists(), f"{page.name}: {target}")

    def test_quickstart_commands_parse(self) -> None:
        commands = re.findall(r"^python3 scripts/cli\.py (.+)$", (ROOT / "README.md").read_text(encoding="utf-8"), re.M)
        self.assertGreater(len(commands), 4)
        for command in commands:
            with self.subTest(command=command):
                build_parser().parse_args(command.split())

    def test_our_own_prompts_pass_our_own_linter(self) -> None:
        profile = json.loads((ROOT / "bot" / "profile.json").read_text(encoding="utf-8"))
        prompts = [(ROOT / "SKILL.md").read_text(encoding="utf-8"), profile["instructions"]]
        prompts += [profile["chief_of_staff_instructions"], profile["teammate_charter"]]
        prompts += [r["prompt"] for r in profile["routines"] + profile["on_demand"]]
        for prompt in prompts:
            self.assertEqual(lint(prompt, COUNT).findings, [])

    def test_the_skill_stays_small(self) -> None:
        # It is loaded into other agents' contexts, so it pays the same fare as everything else.
        self.assertLess(COUNT((ROOT / "SKILL.md").read_text(encoding="utf-8")), 1500)

    def test_the_skill_front_matter(self) -> None:
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"\A---\nname: stowaway\ndescription: Use when ")

    def test_no_stray_characters_or_private_terms(self) -> None:
        marks = [chr(0x2039), chr(0x203A), chr(0xFFFD), chr(0x2014), chr(0x2013)]
        for path, text in _published():
            for mark in marks:
                self.assertNotIn(mark, text, f"{path.name}: {mark!r}")
            for what, pattern in PRIVATE.items():
                found = re.search(pattern, text)
                self.assertIsNone(found, f"{path.name}: {what}: {found and found[0]!r}")

    def test_the_private_patterns_work(self) -> None:
        # Built from pieces so that this file does not match itself.
        samples = {
            "a path on someone's computer": [
                "/home" + "/ann/x",
                "/Users" + "/ann/x",
                "C:" + "\\Users\\ann",
                "/mnt" + "/bot/x",
            ],
            "a project in a private workspace": ["/workspace" + "/my-game/a.py", "/workspace" + "/stowaway-private"],
            "an email address": ["ann" + "@" + "example.org", "1+ann" + "@" + "users.noreply.github.com"],
            "a key": ["sk" + "-proj-abc", "-----" + "BEGIN", "ghp" + "_" + "a" * 36, "AKIA" + "A" * 16],
            "an internal id": ["01234567" + "-89ab-4cde-8f01-23456789abcd"],
        }
        self.assertEqual(samples.keys(), PRIVATE.keys())
        for what, texts in samples.items():
            for text in texts:
                self.assertRegex(text, PRIVATE[what])
        self.assertNotRegex(
            "/workspace" + "/stowaway/scripts and /workspace" + "/stowaway.",
            PRIVATE["a project in a private workspace"],
        )

    @unittest.skipUnless(
        os.environ.get("STOWAWAY_PRIVATE_TERMS"), "set STOWAWAY_PRIVATE_TERMS to a file of your own names"
    )
    def test_no_names_from_the_publishers_own_list(self) -> None:
        # The list stays outside the repository. Written here, it would publish the names it guards.
        terms = Path(os.environ["STOWAWAY_PRIVATE_TERMS"]).read_text(encoding="utf-8").split("\n")
        for term in filter(None, map(str.strip, terms)):
            for path, text in _published():
                self.assertNotRegex(text, rf"(?i)(?<![a-z]){re.escape(term)}(?![a-z])", path.name)

    def test_team_blocks_have_one_wording(self) -> None:
        profile = json.loads((ROOT / "bot" / "profile.json").read_text(encoding="utf-8"))
        page = (ROOT / "bot" / "TEAM_INSTRUCTIONS.md").read_text(encoding="utf-8")
        for key in ("instructions", "chief_of_staff_instructions", "teammate_charter"):
            self.assertIn(f"~~~text\n{profile[key]}\n~~~".replace("~", chr(96)), page, key)
        listing = (ROOT / "bot" / "MARKETPLACE.md").read_text(encoding="utf-8")
        for key in ("template_description", "tagline", "title", "marketplace_category"):
            self.assertIn(profile[key], listing, key)

    def test_the_charter_pays_its_own_fare(self) -> None:
        # Every bot carries it on every call.
        profile = json.loads((ROOT / "bot" / "profile.json").read_text(encoding="utf-8"))
        self.assertLess(COUNT(profile["teammate_charter"]), 80)
        self.assertLess(TokenCounter()(profile["teammate_charter"]), 80)

    def test_the_paper_count(self) -> None:
        papers = set(
            re.findall(r"arxiv\.org/abs/(\d{4}\.\d{5})", (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8"))
        )
        self.assertIn(f"{len(papers)} arXiv papers", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_readme_repeats_the_battle_test_page(self) -> None:
        # CI runs run_battle.py --check, which compares the page with a fresh run.
        page = (ROOT / "benchmarks" / "BATTLE_TEST.md").read_text(encoding="utf-8")
        table = page.split("<!-- battle-test -->")[1].split("<!-- /battle-test -->")[0]
        section = (ROOT / "README.md").read_text(encoding="utf-8").split("### Separate battle test")[1].split("\n## ")[0]
        numbers = set(re.findall(r"\d{1,3}(?:,\d{3})+(?=[^-])|\d+\.\d\d%", table))  # not the 4,000-token budget
        self.assertGreater(len(numbers), 12)
        for number in numbers:
            self.assertIn(number, section)
        for text in (page, section):
            self.assertNotRegex(text, r"(?i)\bindependent")

    def test_readme_shows_the_recorded_headline(self) -> None:
        import run_benchmarks

        results = json.loads((ROOT / "benchmarks" / "results.json").read_text(encoding="utf-8"))
        self.assertIn(run_benchmarks.headline(results[0]).strip(), (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
