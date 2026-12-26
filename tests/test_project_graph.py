"""Slices must fit the budget and must never hide who else touches a component."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402

import fixtures  # noqa: E402
from project_graph import ProjectGraph  # noqa: E402
from tokens import TokenCounter  # noqa: E402

COUNT = TokenCounter("estimate")


class ProjectCase(unittest.TestCase):
    def project(self, files: dict[str, str | bytes]) -> ProjectGraph:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for name, body in files.items():
            path = Path(temporary.name) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body if isinstance(body, bytes) else body.encode())
        return ProjectGraph(temporary.name)


class UnityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.truth = fixtures.game_project(Path(cls.temporary.name))
        cls.graph = ProjectGraph(cls.temporary.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def test_contracts_match_the_generator(self) -> None:
        found = {name: (c.writers, c.readers) for name, c in self.graph.contracts.items()}
        for component, (writers, readers) in self.truth.contracts.items():
            with self.subTest(component=component):
                self.assertEqual(found[component][0], writers)
                # A system that updates a value also reads it, so set writers aside first.
                self.assertEqual(found[component][1] - writers, readers - writers)

    def test_every_budget_is_respected_or_flagged(self) -> None:
        for budget in (0, 50, 400, 1500, 4000, 20_000, 1_000_000):
            sliced = self.graph.slice([self.truth.focus], budget, COUNT)
            self.assertEqual(sliced.tokens, COUNT(sliced.text))
            self.assertTrue(sliced.tokens <= budget or sliced.over_budget, budget)
        self.assertFalse(self.graph.slice([self.truth.focus], 4000, COUNT).over_budget)

    def test_couplings_print_even_when_the_budget_is_gone(self) -> None:
        sliced = self.graph.slice([self.truth.focus], 0, COUNT)
        self.assertTrue(sliced.over_budget)
        self.assertTrue(any(str(c) in sliced.text for c in sliced.contracts))

    def test_slices_are_deterministic(self) -> None:
        again = ProjectGraph(self.temporary.name)
        self.assertEqual(
            self.graph.slice([self.truth.focus], 4000, COUNT).text, again.slice([self.truth.focus], 4000, COUNT).text
        )

    def test_the_focus_file_comes_whole(self) -> None:
        self.assertEqual(self.graph.slice([self.truth.focus], 8000, COUNT).detail[self.truth.focus], "source")


class EngineTests(ProjectCase):
    def test_godot_scene_links_scripts_and_folds_twins(self) -> None:
        coins = "".join(
            f'[node name="Coin{n}" parent="." instance=ExtResource("2")]\nposition = Vector2({n}, 4)\n\n'
            for n in range(30)
        )
        graph = self.project(
            {
                "project.godot": "config_version=5\n",
                "level.tscn": '[gd_scene load_steps=3 format=3]\n\n[ext_resource type="Script" path="res://level.gd" id="1"]\n[ext_resource type="PackedScene" path="res://coin.tscn" id="2"]\n\n[node name="Level" type="Node2D"]\nscript = ExtResource("1")\n\n'
                + coins
                + '[connection signal="won" from="." to="." method="_on_won"]\n',
                "level.gd": "extends Node2D\nsignal won\nfunc _on_won():\n\tpass\n",
                "coin.tscn": '[gd_scene format=3]\n\n[node name="Coin" type="Area2D"]\n',
            }
        )
        self.assertLessEqual(
            {"level.gd", "coin.tscn"},
            graph.nodes["level.tscn"].links | {n for n, node in graph.nodes.items() if "level.tscn" in node.links},
        )
        outline = graph.nodes["level.tscn"].render("outline")
        self.assertIn("30", outline)
        self.assertIn("won", outline)
        self.assertLess(COUNT(outline), COUNT(graph.nodes["level.tscn"].text or "") / 4)

    def test_bevy_queries_become_contracts(self) -> None:
        graph = self.project(
            {
                "src/health.rs": "#[derive(Component)]\npub struct Health(pub f32);\n",
                "src/damage.rs": "fn damage(mut q: Query<&mut Health>) {\n    for mut h in &mut q { h.0 -= 1.0; }\n}\n",
                "src/ui.rs": "fn bar(q: Query<&Health>) {\n    for h in &q { draw(h.0); }\n}\n",
            }
        )
        self.assertIn("Health", graph.slice(["src/ui.rs"], 2000, COUNT).text)
        contract = graph.contracts["Health"]
        self.assertTrue(contract.writers)
        self.assertTrue(contract.readers)

    def test_typescript_and_python_imports_link(self) -> None:
        graph = self.project(
            {
                "web/app.ts": "import { tick } from './loop';\nexport class App {}\n",
                "web/loop.ts": "export function tick(): void {}\n",
                "tool/a.py": "from tool.b import helper\n",
                "tool/b.py": "def helper() -> None: ...\n",
            }
        )
        linked = lambda a, b: b in graph.nodes[a].links or a in graph.nodes[b].links  # noqa: E731
        self.assertTrue(linked("web/app.ts", "web/loop.ts"))
        self.assertTrue(linked("tool/a.py", "tool/b.py"))


class EdgeTests(ProjectCase):
    def test_a_hostile_file_takes_no_time(self) -> None:
        lines = {
            "one long word": "[node " + "a" * 64_000 + "]",
            "unclosed resource": "[node a=SubResource(" + " " * 64_000,
            "unclosed quote": '[node instance=ExtResource("' + " " * 64_000,
            "blank lines": "\n" * 64_000,
            "declarations": "class A : " * 6_400,
        }
        for name, line in lines.items():
            for suffix in ("tscn", "tres", "cs", "shader"):
                with self.subTest(name=name, suffix=suffix):
                    started = time.perf_counter()
                    self.project({f"a.{suffix}": f"[gd_scene]\n{line}\n"}).slice([f"a.{suffix}"], 4000, COUNT)
                    # The first took 59.2 s. It takes milliseconds now, so this allows for slow machines.
                    self.assertLess(time.perf_counter() - started, 2)

    def test_godot_attributes_in_both_styles(self) -> None:
        for reference in ('ExtResource("1_abc")', "ExtResource( 1_abc )"):
            graph = self.project(
                {
                    "a.tscn": '[gd_scene]\n[ext_resource type="PackedScene" path="res://b.tscn" id="1_abc"]\n'
                    f'[node name="Root" type="Node2D"]\n[node name="My \\"B\\"" parent="." instance={reference}]\n',
                    "b.tscn": '[gd_scene]\n[node name="B" type="Node2D"]\n',
                }
            )
            self.assertIn("instance of b.tscn", graph.nodes["a.tscn"].outline)

    def test_binary_empty_and_broken_files_do_not_crash(self) -> None:
        graph = self.project(
            {
                "a.png": b"\x89PNG\0\0\xff",
                "empty.cs": "",
                "bad.tscn": "[node name=",
                "bad.prefab": "--- !u!1 &x\nGameObject",
                "latin.py": b"# caf\xe9\n",
            }
        )
        self.assertIsInstance(graph.slice([], 500, COUNT).text, str)

    def test_an_empty_folder(self) -> None:
        self.assertIsInstance(self.project({}).slice([], 500, COUNT).text, str)

    def test_an_unknown_focus_is_an_error(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.project({"a.py": "x = 1\n"}).slice(["missing.py"], 500, COUNT)

    def test_a_missing_root_is_an_error(self) -> None:
        with self.assertRaises((OSError, ValueError)):
            ProjectGraph("/no/such/folder")

    def test_links_out_of_the_project_are_not_followed(self) -> None:
        graph = self.project({"a.py": "x = 1\n"})
        (graph.root / "escape").symlink_to("/etc")
        self.assertFalse(any("passwd" in path for path in ProjectGraph(graph.root).nodes))


class NoteTests(ProjectCase):
    """What was not read is said."""

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_a_named_pipe_does_not_block(self) -> None:
        graph = self.project({"a.py": "x = 1\n"})
        for name in ("x.json", "y.meta", "z.py"):
            os.mkfifo(graph.root / name)
        graph = ProjectGraph(graph.root)  # used to wait for ever for a writer
        self.assertEqual(set(graph.nodes), {"a.py"})
        self.assertIn("not regular files, so not read: x.json, y.meta, z.py", graph.notes()[0])

    def test_a_go_project_is_outlined_and_its_limit_is_said(self) -> None:
        graph = self.project(
            {
                "go.mod": "module example.com/shop\n",
                "main.go": 'package main\n\nimport "example.com/shop/store"\n\nfunc main() {\n\tvar s store.Ledger\n\ts.Post()\n}\n',
                "store/ledger.go": "package store\n\ntype Ledger struct{}\n\nfunc (l *Ledger) Post() {}\n",
            }
        )
        text = graph.slice(["main.go"], 500, COUNT).text
        self.assertIn("main.go [script, ", text)
        self.assertIn("func main()", text)
        self.assertIn("store/ledger.go", graph.nodes["main.go"].links)
        self.assertIn("Go files are outlined, but imports are not followed", graph.notes()[0])

    def test_languages_that_are_not_read_are_named(self) -> None:
        (note,) = self.project({"a.py": "x = 1\n", "A.java": "class A {}", "B.java": "class B {}", "c.rb": ""}).notes()
        self.assertIn("listed by name only: 2 .java, 1 .rb", note)

    def test_skipped_folders_are_named(self) -> None:
        graph = self.project({"a.ts": "", "bin/cli.ts": "", "web/node_modules/x/i.js": "", ".git/config": ""})
        self.assertEqual(graph.notes(), ["note: skipped as build output or dependencies: bin, web/node_modules"])
        with self.assertRaisesRegex(FileNotFoundError, "is in bin/, which is skipped"):
            graph.slice(["bin/cli.ts"], 500, COUNT)

    def test_an_ordinary_project_has_no_notes(self) -> None:
        self.assertEqual(self.project({"a.py": "x = 1\n", "logo.png": b"\x89PNG"}).notes(), [])


if __name__ == "__main__":
    unittest.main()
