"""Docs drift. These checks keep every command, link and claim in them tied to the code."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import json  # noqa: E402
import re  # noqa: E402
import unittest  # noqa: E402

from cache_linter import lint  # noqa: E402
from cli import build_parser  # noqa: E402
from tokens import TokenCounter  # noqa: E402

PAGES = sorted([*ROOT.glob("*.md"), *ROOT.glob("bot/*.md"), *ROOT.glob("benchmarks/*.md")])
COUNT = TokenCounter("estimate")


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
        # Built from pieces so that this file does not match itself.
        private = ["/home" + "/", "sk" + "-proj", "-----" + "BEGIN", "@" + "gmail"]
        marks = [chr(0x2039), chr(0x203A), chr(0xFFFD), chr(0x2014), chr(0x2013)]
        for path in ROOT.rglob("*"):
            if path.suffix in {".md", ".py", ".json", ".toml", ".yml"} and ".git" not in path.parts:
                text = path.read_text(encoding="utf-8")
                for term in private + marks:
                    self.assertNotIn(term, text, f"{path.name}: {term!r}")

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

    def test_readme_shows_the_recorded_headline(self) -> None:
        import run_benchmarks

        results = json.loads((ROOT / "benchmarks" / "results.json").read_text(encoding="utf-8"))
        self.assertIn(run_benchmarks.headline(results[0]).strip(), (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
