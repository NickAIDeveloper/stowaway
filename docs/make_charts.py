"""Draw the two README charts from the recorded benchmark files. Nothing here is typed by hand.

    python3 docs/make_charts.py

Reads benchmarks/results.json (the tiktoken/o200k_base entry) and the log table in
benchmarks/REAL_WORLD.md, and writes docs/assets/benchmark-savings.png and
docs/assets/loghub-compression.png. Needs matplotlib, which the tools themselves do not.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "docs" / "assets"

NAVY = "#0F2340"
NAVY_BAR = "#1E3A63"
AMBER = "#E8A33D"
AMBER_DARK = "#B8741A"
CARD = "#FBF8F2"
INK = "#14233B"
MUTED = "#5B6779"
REFUSED = "#9AA3B2"

plt.rcParams["font.family"] = "DejaVu Sans"


def card(fig: plt.Figure) -> None:
    fig.patch.set_facecolor(CARD)
    fig.patches.append(
        FancyBboxPatch(
            (0.006, 0.008), 0.988, 0.984, boxstyle="round,pad=0,rounding_size=0.02",
            transform=fig.transFigure, facecolor=CARD, edgecolor="#D9D2C3", linewidth=1.6,
            mutation_aspect=fig.get_figheight() / fig.get_figwidth(), zorder=-1,
        )
    )


def synthetic() -> list[tuple[str, int, int, str]]:
    results = json.loads((ROOT / "benchmarks" / "results.json").read_text(encoding="utf-8"))
    r = next(item for item in results if item["counter"] == "tiktoken/o200k_base")
    cut = lambda a, b: f"{1 - b / a:.1%}"  # noqa: E731  same rounding as the README table
    log, project, handoff, session = r["log"], r["project"], r["handoff"], r["session"]
    raw, dig = log["raw log"]["tokens"], log["stowaway digest"]["tokens"]
    use, sli = project["every script using those types"]["tokens"], project["stowaway slice"]["tokens"]
    full, env = handoff["full state each round"]["tokens"], handoff["stowaway envelopes, pointers opened once"]["tokens"]
    before, after = session["before"]["input_tokens"], session["after"]["input_tokens"]
    return [
        ("Failed game build log", raw, dig, cut(raw, dig)),
        ("ECS code around one system", use, sli, cut(use, sli)),
        ("12 refactor handoffs", full, env, cut(full, env)),
        (f"Game session, {session['calls']} calls\n(input tokens re-read)", before, after, f"{session['token_reduction']:.1%}"),
    ]


def draw_synthetic() -> None:
    rows = synthetic()
    fig, ax = plt.subplots(figsize=(11, 6.2), dpi=180)
    card(fig)
    ax.set_facecolor(CARD)
    height = 0.36
    for i, (_, before, after, pct) in enumerate(rows):
        y = len(rows) - 1 - i
        ax.barh(y + height / 2, before, height, color=NAVY_BAR, zorder=3)
        ax.barh(y - height / 2, after, height, color=AMBER, zorder=3)
        ax.text(before * 1.12, y + height / 2, f"{before:,}", va="center", ha="left", color=NAVY_BAR, fontsize=10, fontweight="bold")
        ax.text(after * 1.12, y - height / 2, f"{after:,}", va="center", ha="left", color=AMBER_DARK, fontsize=10, fontweight="bold")
        ax.text(0.985, y, f"{pct} smaller", transform=ax.get_yaxis_transform(), va="center", ha="right",
                color=INK, fontsize=12, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.35", facecolor="#F3E6CC", edgecolor=AMBER, linewidth=1))
    ax.set_xscale("log")
    ax.set_xlim(300, 3e8)
    ax.set_yticks([len(rows) - 1 - i for i in range(len(rows))])
    ax.set_yticklabels([row[0] for row in rows], fontsize=11, color=INK)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    ax.set_xlabel("Tokens, logarithmic scale", color=MUTED, fontsize=10)
    ax.tick_params(axis="x", colors=MUTED, labelsize=9)
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x", color="#E4DDCF", zorder=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#D9D2C3")
    handles = [plt.Rectangle((0, 0), 1, 1, color=NAVY_BAR), plt.Rectangle((0, 0), 1, 1, color=AMBER)]
    ax.legend(handles, ["Before", "After Stowaway"], loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2,
              frameon=False, fontsize=10, labelcolor=INK)
    fig.suptitle("Synthetic benchmarks: tokens before and after Stowaway", x=0.04, y=0.955, ha="left",
                 fontsize=16, fontweight="bold", color=NAVY)
    fig.text(0.04, 0.895, "Synthetic replay counted with tiktoken/o200k_base (reproducible via benchmark --check)",
             ha="left", fontsize=10.5, color=MUTED)
    fig.subplots_adjust(left=0.25, right=0.96, top=0.80, bottom=0.11)
    fig.savefig(ASSETS / "benchmark-savings.png", dpi=180, facecolor=CARD)
    plt.close(fig)


def loghub() -> list[tuple[str, int, int, str, bool]]:
    text = (ROOT / "benchmarks" / "REAL_WORLD.md").read_text(encoding="utf-8")
    rows = []
    for line in text.splitlines():
        m = re.match(r"^\| ([\w]+) \| ([\d,]+) \| ([\d,]+) \| ([\d.]+%) \| (.+) \|$", line)
        if m and m.group(1) != "Log":
            name, tokens, digest, smaller, outcome = m.groups()
            rows.append((name, int(tokens.replace(",", "")), int(digest.replace(",", "")), smaller, outcome.strip() == "audit passed"))
    return rows


def draw_loghub() -> None:
    rows = sorted(loghub(), key=lambda row: float(row[3].rstrip("%")), reverse=True)
    fig, ax = plt.subplots(figsize=(11, 8.2), dpi=180)
    card(fig)
    ax.set_facecolor(CARD)
    for i, (_name, tokens, digest, smaller, passed) in enumerate(rows):
        y = len(rows) - 1 - i
        value = float(smaller.rstrip("%"))
        if passed:
            ax.barh(y, value, 0.66, color=NAVY_BAR, zorder=3)
            if value >= 80:
                ax.text(value - 1.5, y, f"{smaller} smaller", va="center", ha="right", color="white", fontsize=10, fontweight="bold", zorder=4)
                ax.text(value + 1.5, y, f"{tokens:,} to {digest:,} tokens", va="center", ha="left", color=INK, fontsize=9.5)
            else:
                ax.text(value + 1.5, y, f"{smaller} smaller   ({tokens:,} to {digest:,} tokens)", va="center", ha="left", color=INK, fontsize=9.5)
        else:
            ax.barh(y, 100, 0.66, facecolor="none", edgecolor=REFUSED, hatch="////", linewidth=1.2, zorder=3)
            ax.text(1.5, y, f"Refused: returned unchanged, {smaller} smaller ({tokens:,} tokens). Folding it could lose facts.",
                    va="center", ha="left", color="#4A5464", fontsize=9.5, fontstyle="italic",
                    bbox=dict(facecolor=CARD, edgecolor="none", pad=1.5))
    ax.set_yticks([len(rows) - 1 - i for i in range(len(rows))])
    ax.set_yticklabels([row[0] for row in rows], fontsize=10.5, color=INK)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    ax.set_xlim(0, 128)
    ax.set_xticks([0, 20, 40, 60, 80, 100])
    ax.set_xticklabels(["0%", "20%", "40%", "60%", "80%", "100%"])
    ax.set_xlabel("Smaller by", color=MUTED, fontsize=10)
    ax.tick_params(axis="x", colors=MUTED, labelsize=9)
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x", color="#E4DDCF", zorder=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#D9D2C3")
    passed = sum(1 for row in rows if row[4])
    fig.suptitle("Real-world logs: Loghub, 2,000 lines each", x=0.04, y=0.955, ha="left", fontsize=16, fontweight="bold", color=NAVY)
    fig.text(0.04, 0.905, f"Counted with tiktoken/o200k_base. The digest passed its own audit on {passed} logs and refused {len(rows) - passed}.",
             ha="left", fontsize=10.5, color=MUTED)
    fig.subplots_adjust(left=0.13, right=0.96, top=0.86, bottom=0.08)
    fig.savefig(ASSETS / "loghub-compression.png", dpi=180, facecolor=CARD)
    plt.close(fig)


if __name__ == "__main__":
    ASSETS.mkdir(parents=True, exist_ok=True)
    draw_synthetic()
    draw_loghub()
    for row in synthetic():
        print(row)
    for row in loghub():
        print(row)
