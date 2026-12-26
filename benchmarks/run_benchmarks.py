"""Reproducible benchmarks. Every number in README.md and RESULTS.md comes from this file.

    python3 benchmarks/run_benchmarks.py            print the results
    python3 benchmarks/run_benchmarks.py --write    also rewrite RESULTS.md, results.json, README table
    python3 benchmarks/run_benchmarks.py --check    exit 1 if results differ from results.json or RESULTS.md
                                                    needs tiktoken, which counted the README table
    ... --check --estimate-only                     check only the built-in estimator's results

The workloads are synthetic and seeded (see fixtures.py). These benchmarks measure tokens,
modelled cost, and whether planted evidence survives. They do not run a language model, so they
say nothing about task success.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import fare  # noqa: E402
import fixtures  # noqa: E402
import merkle  # noqa: E402
from cache_linter import common_prefix, repartition  # noqa: E402
from context_distiller import distill_log, read_places  # noqa: E402
from project_graph import ProjectGraph  # noqa: E402
from tokens import TokenCounter  # noqa: E402
from replay import Pricing, replay  # noqa: E402
from surface_audit import SEARCH_TOOL_TOKENS, _tools, audit_surface  # noqa: E402
from transcripts import Event, Session, load  # noqa: E402
from waste_profiler import profile  # noqa: E402

Result = dict[str, object]


def _kept(facts: list[fixtures.Fact], text: str) -> int:
    """Planted facts still present. A location counts whether printed as a:1 or a(1,2)."""
    places = read_places(text)
    return sum(
        all(needle in text for needle in fact.needles) and (fact.place is None or fact.place in places)
        for fact in facts
    )


def _to_budget(lines: list[str], budget: int, count: TokenCounter, *, tail: bool) -> str:
    """The most whole lines from one end that fit the budget, by bisection."""
    low, high = 0, len(lines)
    while low < high:
        middle = (low + high + 1) // 2
        part = lines[-middle:] if tail else lines[:middle]
        low, high = (middle, high) if count("\n".join(part)) <= budget else (low, middle - 1)
    return "\n".join(lines[-low:] if tail and low else lines[:low])


def _grep(lines: list[str], after: int) -> str:
    hits = {i + k for i, line in enumerate(lines) if re.search("error|exception", line, re.I) for k in range(after + 1)}
    return "\n".join(lines[i] for i in sorted(hits) if i < len(lines))


def bench_log(count: TokenCounter) -> tuple[Result, str]:
    log = fixtures.game_log()
    result = distill_log(log.text, count, source="build.log")
    lines = log.text.splitlines()
    half = result.tokens // 2
    rivals = {
        "raw log": log.text,
        "tail, same size": _to_budget(lines, result.tokens, count, tail=True),
        "head and tail, same size": _to_budget(lines, half, count, tail=False)
        + "\n"
        + _to_budget(lines, half, count, tail=True),
        "grep error lines": _grep(lines, 0),
        "grep error lines, plus one after": _grep(lines, 1),
        "stowaway digest": result.text,
    }
    return {
        name: {"tokens": count(text), "facts": _kept(log.facts, text), "of": len(log.facts)}
        for name, text in rivals.items()
    }, result.text


def bench_project(count: TokenCounter, folder: Path) -> tuple[Result, str, str]:
    project = fixtures.game_project(folder)
    graph = ProjectGraph(folder)
    focus = graph.nodes[project.focus]
    touching = {c: wr for c, wr in project.contracts.items() if c in (focus.text or "")}
    needed = {(c, system) for c, (writers, readers) in touching.items() for system in writers | readers}
    named = [n for n in graph.nodes.values() if n.text and n is not focus and Path(n.path).stem in (focus.text or "")]
    everything = "\n".join(n.text for n in graph.nodes.values() if n.text)
    opened = "\n".join(n.text or "" for n in [focus, *named])
    using = "\n".join(
        n.text for n in graph.nodes.values() if n.text and n.kind == "script" and any(c in n.text for c in touching)
    )
    sliced = graph.slice([project.focus], 4000, count).text

    def couplings(text: str) -> int:
        """A coupling is known when one line or one file ties the system to the component."""
        rows = text.split("\n")
        by_line = {(c, s) for c, s in needed for row in rows if c in row and s in row}
        by_source = {(c, s) for c, s in needed if re.search(rf"struct {s}\b[^\x00]*?Query<[^\n]*{c}\b", text)}
        return len(by_line | by_source)

    rivals = {
        "every text file": everything,
        "edited file plus the types it names": opened,
        "every script using those types": using,
        "stowaway slice": sliced,
    }
    return (
        {
            name: {"tokens": count(text), "couplings": couplings(text), "of": len(needed)}
            for name, text in rivals.items()
        },
        sliced,
        using,
    )


def bench_handoff(count: TokenCounter, folder: Path) -> tuple[Result, list[str], list[str]]:
    states = fixtures.refactor_states()
    hold = merkle.CargoHold(folder / "cargo")
    held = sent = None
    envelopes, wholes, verified = [], [], 0
    for state in states:
        stowed = merkle.stow(state, hold, count)  # type: ignore[arg-type]
        envelope = merkle.seal(sent, stowed, count)
        held, exact = merkle.open_envelope(json.loads(merkle.canonical(envelope)), held)
        verified += exact and merkle.digest(merkle.unstow(held, hold)) == merkle.digest(state)  # type: ignore[arg-type]
        sent = stowed
        envelopes.append(merkle.canonical(envelope))
        wholes.append(json.dumps(state, indent=2))
    pasted = sum(count(text) for text in wholes)
    # Pointers are not free if someone opens them. Charge one reading of everything stowed.
    note = "".join(hold.get(sha) for sha in sorted(set(merkle.pointers(held))))
    envelopes[0] += "\n" + note
    return (
        {
            "full state each round": {"tokens": pasted, "verified": None},
            "full state, compact JSON": {"tokens": sum(count(merkle.canonical(s)) for s in states), "verified": None},  # type: ignore[arg-type]
            "stowaway envelopes, pointers opened once": {
                "tokens": sum(map(count, envelopes)),
                "verified": verified,
                "of": len(states),
            },
        },
        wholes,
        envelopes,
    )


def bench_session(
    count: TokenCounter, log: str, digest: str, using: str, sliced: str, wholes: list[str], envelopes: list[str]
) -> Result:
    """One lead agent: read the build, read the code, then twelve rounds of refactor handoffs."""
    system = "You lead an ECS refactor of a game. Verify each step.\n" + "\n".join(
        f"Guideline {n}: keep system {n} deterministic." for n in range(120)
    )

    def run(build: str, code: str, handoffs: list[str]) -> Session:
        events = [
            Event("system", system),
            Event("user", "Fix the build, then finish the refactor."),
            Event("assistant", "shell(build)"),
            Event("tool", build, tool="shell"),
            Event("assistant", "read the systems that touch health"),
            Event("tool", code, tool="read"),
        ]
        for number, handoff in enumerate(handoffs):
            events += [
                Event("assistant", f"Round {number}: assign two tasks and wait for the report."),
                Event("relay", handoff, sender="gameplay"),
                Event("assistant", f"Round {number}: checked the report, build is the next gate."),
            ]
        return Session("lead", "lead", tuple(events))

    pricing = Pricing(fare.GROK_4_7, count)
    before = replay([run(log, using, wholes)], pricing)
    # A disciplined agent already greps the log and minifies its JSON. Beating it is the real test.
    compact = [merkle.canonical(json.loads(text)) for text in wholes]
    careful = replay([run(_grep(log.splitlines(), 1), using, compact)], pricing)
    after = replay([run(digest, sliced, envelopes)], pricing)
    return {
        "calls": before.calls,
        "before": {"input_tokens": round(before.input_tokens), "dollars": round(before.dollars, 4)},
        "careful": {"input_tokens": round(careful.input_tokens), "dollars": round(careful.dollars, 4)},
        "cost_reduction_vs_careful": round(1 - after.dollars / careful.dollars, 4),
        "after": {"input_tokens": round(after.input_tokens), "dollars": round(after.dollars, 4)},
        "token_reduction": round(1 - after.input_tokens / before.input_tokens, 4),
        "cost_reduction": round(1 - after.dollars / before.dollars, 4),
    }


def bench_cache(count: TokenCounter) -> Result:
    """Measured on real consecutive renderings, not on the linter's own estimate."""

    def shared(prompts: list[str]) -> float:
        return statistics.mean(
            count(b[: common_prefix(a, b)]) / count(b) for a, b in zip(prompts, prompts[1:], strict=False)
        )

    prompts = [fixtures.routine_prompt(n) for n in range(24)]
    before, after = shared(prompts), shared([repartition(p) for p in prompts])
    k = fare.GROK_4_7.rho
    return {
        "renders": len(prompts),
        "tokens": count(prompts[0]),
        "shared_prefix_before": round(before, 4),
        "shared_prefix_after": round(after, 4),
        # Average price of one prompt token as a share of the uncached price, on a warm cache.
        "price_multiplier_before": round(1 - before * (1 - k), 4),
        "price_multiplier_after": round(1 - after * (1 - k), 4),
    }


def bench_team(count: TokenCounter, folder: Path) -> Result:
    def team(name: str, **options: int) -> list[Session]:
        path = folder / f"{name}.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in fixtures.team_transcript(**options)), encoding="utf-8")
        return load([path])

    sessions = team("team")
    base = profile(sessions, count)
    trimmed = profile(team("trimmed", log_lines=12), count)
    reader = sum(d for (agent, _), d in base.before.by_origin.items() if agent == "builder")
    pasted = sum(d for (_, origin), d in base.before.by_origin.items() if origin == "bot:builder")
    grid = {}
    for ttl, label in ((None, "cache never expires"), (300.0, "5 minute cache"), (0.001, "cache never survives")):
        for p in (0.0, 0.5, 1.0):
            run = profile(sessions, count, ttl=ttl, open_probability=p)
            grid[f"{label}, pointers opened {p:.0%}"] = round(run.reduction, 4)
    return {
        "sessions": len(sessions),
        "bots": len({s.agent for s in sessions}),
        "calls": base.before.calls,
        "input_tokens_before": round(base.before.input_tokens),
        "input_tokens_after": round(base.after.input_tokens),
        "dollars_before": round(base.before.dollars, 4),
        "dollars_after": round(base.after_dollars, 4),
        "reduction": round(base.reduction, 4),
        "trimmed_dollars_before": round(trimmed.before.dollars, 4),
        "trimmed_dollars_after": round(trimmed.after_dollars, 4),
        "trimmed_reduction": round(trimmed.reduction, 4),
        "fixes": {s.waste.key: round(s.dollars, 4) for s in base.savings},
        "builder_share_by_reader": round(reader / base.before.dollars, 4),
        "builder_share_by_sender": round((reader + pasted) / base.before.dollars, 4),
        "sensitivity": grid,
    }


def bench_surface(count: TokenCounter) -> Result:
    """Choose what to defer from 40 sessions, then price the choice on 200 it has not seen.

    Prices come from walking each session call by call, not from the formula that made the choice.
    """
    world = fixtures.tool_world()
    items = {item.name: item for item in _tools(world.catalog, "tools")}
    size = {name: count(item.text) for name, item in items.items()}
    stub = {name: count(item.stub) for name, item in items.items()}
    rng = random.Random(99)
    calls, start, growth = 20, 6000, 700  # a session's length, opening context, and growth per call

    def needs() -> dict[str, int]:
        return {name: rng.randrange(1, calls + 1) for name, p in world.odds.items() if rng.random() < p}

    filler = "context " * start
    history = [
        Session(
            f"s{n}",
            "builder",
            (
                Event("user", filler),
                *(Event("assistant", f"{name}(...)" if name else "next") for name in [*needs(), *[""] * calls][:calls]),
            ),
        )
        for n in range(40)
    ]
    deferred = {v.item.name for v in audit_surface(list(items.values()), count, history).deferred}
    unseen = [needs() for _ in range(200)]
    prices = fare.GROK_4_7

    def dollars(away: set[str]) -> float:
        pinned = sum(stub[n] if n in away else size[n] for n in size) + (SEARCH_TOOL_TOKENS if away else 0)
        total = 0.0
        for need in unseen:
            loaded, lookups = 0, {n: at for n, at in need.items() if n in away}
            for call in range(1, calls + 1):
                context = start + growth * call
                total += prices.call_cost(pinned + loaded, 0, 0)
                for name in (n for n, at in lookups.items() if at == call):
                    # One more call asks for the definition, which is then read uncached once.
                    total += prices.call_cost(pinned + loaded + context, size[name], 40)
                    loaded += size[name]
        return total / len(unseen)

    pin, everything, chosen = dollars(set()), dollars(set(size)), dollars(deferred)
    return {
        "tools": len(size),
        "tokens": sum(size.values()),
        "deferred": len(deferred),
        "pin_all": round(pin, 5),
        "defer_all": round(everything, 5),
        "chosen": round(chosen, 5),
        "reduction": round(1 - chosen / pin, 4),
        "reduction_vs_defer_all": round(1 - chosen / everything, 4),
    }


def bench_refusals() -> Result:
    """Cases where the obvious optimisation loses money and the model says so."""
    evict = fare.eviction_calls(3000, 60, 40_000)
    ship = fare.ship_or_point(600, fare.Receiver("qa", 3, 60_000, 0.9))
    small = fare.delegation(
        hub_context=9000, hub_calls_after=4, work_calls=2, raw_output=700, bootstrap=8000, report=300
    )
    return {
        "evict 3,000 tokens under a 40,000-token suffix": f"needs {evict:.1f} more calls to pay back",
        "point to a 600-token body, 90% likely to be opened": f"{ship.verdict}: ship {ship.ship:,.0f}, point {ship.point:,.0f}",
        "delegate a two-call lookup": f"{small.verdict}: inline {small.inline:,.0f}, delegated {small.delegated:,.0f}",
    }


def run(counter: str) -> Result:
    count = TokenCounter(counter)  # type: ignore[arg-type]
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        log, digest = bench_log(count)
        project, sliced, using = bench_project(count, folder / "game")
        handoff, wholes, envelopes = bench_handoff(count, folder / "hold")
        return {
            "counter": count.name,
            "log": log,
            "project": project,
            "handoff": handoff,
            "session": bench_session(count, fixtures.game_log().text, digest, using, sliced, wholes, envelopes),
            "cache": bench_cache(count),
            "team": bench_team(count, folder),
            "surface": bench_surface(count),
            "refusals": bench_refusals(),
        }


# --- output ---------------------------------------------------------------------------------


def headline(r: dict) -> str:
    log, project, handoff, session, cache, team, surface = (
        r[k] for k in ("log", "project", "handoff", "session", "cache", "team", "surface")
    )
    cut = lambda a, b: f"{1 - b / a:.1%}"  # noqa: E731
    raw, dig = log["raw log"], log["stowaway digest"]
    use, sli = project["every script using those types"], project["stowaway slice"]
    full, env = handoff["full state each round"], handoff["stowaway envelopes, pointers opened once"]
    return "\n".join(
        [
            "| Workload | Before | After | Change | What was checked |",
            "|---|---:|---:|---:|---|",
            f"| Failed game build log | {raw['tokens']:,} tokens | {dig['tokens']:,} | -{cut(raw['tokens'], dig['tokens'])} | {dig['facts']} of {dig['of']} planted errors kept, with file and line |",
            f"| ECS code around one system | {use['tokens']:,} tokens | {sli['tokens']:,} | -{cut(use['tokens'], sli['tokens'])} | {sli['couplings']} of {sli['of']} reader and writer links kept |",
            f"| 12 refactor handoffs | {full['tokens']:,} tokens | {env['tokens']:,} | -{cut(full['tokens'], env['tokens'])} | {env['verified']} of {env['of']} states rebuilt exactly |",
            f"| Game session, {session['calls']} calls, raw habits | ${session['before']['dollars']:.2f} | ${session['after']['dollars']:.2f} | -{session['cost_reduction']:.1%} | replayed at list prices |",
            f"| Same session, already grepping and minifying | ${session['careful']['dollars']:.2f} | ${session['after']['dollars']:.2f} | -{session['cost_reduction_vs_careful']:.1%} | the fairer comparison |",
            f"| Team of {team['bots']} bots, {team['calls']} calls, pasted logs | ${team['dollars_before']:.2f} | ${team['dollars_after']:.2f} | -{team['reduction']:.1%} | replayed, fixes re-priced in turn |",
            f"| Same team, logs already trimmed | ${team['trimmed_dollars_before']:.2f} | ${team['trimmed_dollars_after']:.2f} | -{team['trimmed_reduction']:.1%} | the fairer comparison |",
            f"| {surface['tools']} tool definitions, per session | ${surface['pin_all']:.4f} | ${surface['chosen']:.4f} | -{surface['reduction']:.1%} | priced on 200 sessions the choice had not seen |",
            f"| Routine prompt shared between runs | {cache['shared_prefix_before']:.1%} | {cache['shared_prefix_after']:.1%} | | measured on {cache['renders']} consecutive renderings |",
        ]
    )


def _table(rows: dict, columns: list[str], label: str) -> list[str]:
    def cell(row: dict, column: str) -> str:
        value = row.get(column)
        if column == "tokens":
            return f"{value:,}"
        return "not checked" if value is None else f"{value} of {row['of']}"

    return [f"| {label} | " + " | ".join(columns) + " |", "|---|" + "---:|" * len(columns)] + [
        f"| {name} | " + " | ".join(cell(row, c) for c in columns) + " |" for name, row in rows.items()
    ]


def markdown(results: list[dict]) -> str:
    out = [
        "# Benchmark results",
        "",
        "Generated by `python3 benchmarks/run_benchmarks.py --write`. Do not edit by hand.",
        "",
        "The workloads are synthetic and seeded. The dollar figures are a replay at grok-4.7 list prices, not a bill. No language model was run, so nothing here measures task success.",
        "",
    ]
    for r in results:
        team, session = r["team"], r["session"]
        out += [f"## Counted with {r['counter']}", "", headline(r), "", "### Build log: what each method keeps", ""]
        out += _table(r["log"], ["tokens", "facts"], "Method")
        out += ["", "### Project slice: what each reading of the code reveals", ""] + _table(
            r["project"], ["tokens", "couplings"], "Reading"
        )
        out += ["", "### Handoffs over 12 rounds", ""] + _table(r["handoff"], ["tokens", "verified"], "Method")
        out += [
            "",
            "### Whole game session",
            "",
            f"{session['calls']} calls. Input tokens re-read: {session['before']['input_tokens']:,} before, {session['after']['input_tokens']:,} after ({session['token_reduction']:.1%} less).",
            "",
            "### Prompt cache",
            "",
            f"The routine prompt is {r['cache']['tokens']:,} tokens. On a warm cache the average input token costs {r['cache']['price_multiplier_before']:.2f} of the uncached price before the rewrite and {r['cache']['price_multiplier_after']:.2f} after.",
            "",
            "### Team",
            "",
            f"{team['sessions']} sessions, {team['input_tokens_before']:,} input tokens re-read before and {team['input_tokens_after']:,} after.",
            "",
            "| Fix | Extra saving |",
            "|---|---:|",
            *[f"| {k} | ${v:.4f} |" for k, v in team["fixes"].items()],
            "",
            f"The builder bot looks like {team['builder_share_by_reader']:.1%} of the cost when cost is charged to the reader, and {team['builder_share_by_sender']:.1%} when its pasted logs are charged to it.",
            "",
            "Sensitivity of the team saving to the two assumptions that matter:",
            "",
            "| Assumption | Saving |",
            "|---|---:|",
            *[f"| {k} | {v:.1%} |" for k, v in team["sensitivity"].items()],
            "",
            "### Tool definitions",
            "",
            f"{r['surface']['tools']} synthetic tools, {r['surface']['tokens']:,} tokens. The audit saw 40 sessions and chose {r['surface']['deferred']} tools to load on demand. Each policy was then priced call by call on 200 other sessions.",
            "",
            "| Policy | Cost per session |",
            "|---|---:|",
            f"| keep every definition pinned | ${r['surface']['pin_all']:.4f} |",
            f"| load every definition on demand | ${r['surface']['defer_all']:.4f} |",
            f"| Stowaway's choice | ${r['surface']['chosen']:.4f} |",
            "",
        ]
    out += [
        "## When the answer is no",
        "",
        "| Tempting move | Verdict |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in results[0]["refusals"].items()],
        "",
    ]
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--estimate-only", action="store_true", help="with --check, leave out the tiktoken results")
    args = parser.parse_args()
    if args.estimate_only and not args.check:
        parser.error("--estimate-only goes with --check")
    results = [run("estimate")]
    if not args.estimate_only:
        try:
            results.insert(0, run("tiktoken"))
        except RuntimeError as error:
            print(f"note: {error}", file=sys.stderr)
            if args.check:
                print(
                    "not checked: the README table is counted with tiktoken. Install it, or pass --estimate-only "
                    "to check the built-in estimator alone",
                    file=sys.stderr,
                )
                return 1
    saved = ROOT / "benchmarks" / "results.json"
    if args.check:
        recorded = {r["counter"]: r for r in json.loads(saved.read_text(encoding="utf-8"))}
        for result in results:
            if json.loads(json.dumps(result)) != recorded.get(result["counter"]):
                print(f"results for {result['counter']} differ from results.json", file=sys.stderr)
                return 1
        page = (ROOT / "benchmarks" / "RESULTS.md").read_text(encoding="utf-8")
        if not args.estimate_only and markdown(results) != page:
            print("RESULTS.md differs from the results", file=sys.stderr)
            return 1
        left_out = ". Not checked: tiktoken, which counted the README table" if args.estimate_only else ""
        print(f"reproduced: {', '.join(str(r['counter']) for r in results)}{left_out}")
        return 0
    text = markdown(results)
    if args.write:
        if len(results) < 2:
            print("refusing to write: install tiktoken so both counters are recorded", file=sys.stderr)
            return 1
        saved.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        (ROOT / "benchmarks" / "RESULTS.md").write_text(text, encoding="utf-8")
        readme = ROOT / "README.md"
        if readme.exists():
            page = readme.read_text(encoding="utf-8")
            page = re.sub(
                r"(<!-- benchmarks -->\n).*?(<!-- /benchmarks -->)",
                lambda m: m[1] + headline(results[0]) + "\n" + m[2],
                page,
                flags=re.DOTALL,
            )
            readme.write_text(page, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
