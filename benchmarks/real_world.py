"""Run the distiller and the slicer on public data nobody wrote for this project.

    git clone https://github.com/logpai/loghub
    git clone https://github.com/godotengine/godot-demo-projects
    python3 benchmarks/real_world.py --loghub loghub --godot godot-demo-projects

Synthetic fixtures can flatter the code that was written beside them. These cannot. The data is
not vendored; REAL_WORLD.md records the commits used.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from context_distiller import distill_log  # noqa: E402
from project_graph import ProjectGraph  # noqa: E402
from tokens import TokenCounter  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--loghub", type=Path)
    parser.add_argument("--godot", type=Path)
    parser.add_argument("--budget", type=int, default=3000)
    args = parser.parse_args()
    count = TokenCounter()
    print(f"Counted with {count.name}.\n")
    if args.loghub:
        print("| Log (2,000 lines each) | Tokens | Digest | Smaller by | Outcome |")
        print("|---|---:|---:|---:|---|")
        for path in sorted(args.loghub.glob("*/*_2k.log")):
            text = path.read_text(encoding="utf-8", errors="replace")
            result = distill_log(text, count, source=path.name)
            print(
                f"| {path.parent.name} | {result.raw_tokens:,} | {result.tokens:,} | {result.reduction:.1%} | {result.reason} |"
            )
        print()
    if args.godot:
        rows = []
        for project in sorted(args.godot.rglob("project.godot")):
            graph = ProjectGraph(project.parent)
            scripts = [n for n in graph.nodes.values() if n.path.endswith(".gd") and n.text]
            if not scripts:
                continue
            focus = max(scripts, key=lambda n: (len(n.text or ""), n.path))
            sliced = graph.slice([focus.path], args.budget, count)
            whole = sum(count(n.text) for n in graph.nodes.values() if n.text)
            rows.append((whole, sliced.tokens, sliced.over_budget))
        big = [r for r in rows if r[0] > args.budget]
        print(
            f"Godot demo projects with GDScript: {len(rows)}. Larger than the {args.budget:,}-token budget: {len(big)}."
        )
        print(
            f"Text in those {len(big)}: {sum(r[0] for r in big):,} tokens. Slices around each project's longest script: {sum(r[1] for r in big):,} tokens."
        )
        print(
            f"Median reduction {statistics.median(1 - r[1] / r[0] for r in big):.1%}. Slices over budget: {sum(r[2] for r in rows)}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
