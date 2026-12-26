#!/usr/bin/env python3
"""Stowaway command line. Run ``python3 scripts/cli.py --help``.

Results go to stdout and notes go to stderr, so an agent can pipe a digest onward without
carrying the commentary. Exit codes: 0 done, 1 a check failed, 2 bad input, 3 a handoff that leaves
the receiver out of step with the sender.
"""

from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
from pathlib import Path
from collections.abc import Sequence

import fare
import merkle
from cache_linter import compare, lint
from context_distiller import distill_log
from project_graph import ProjectGraph
from tokens import TokenCounter
from replay import Pricing
from surface_audit import audit_surface, compare_catalogs, load_catalog, surface_report
from team_oversight import audit_fleet, fleet_report, gather_evidence, load_routines, parse_usage, triage, triage_report
from transcripts import infer_senders, load
from waste_profiler import profile, progress, report, summary

VERSION = "0.1.4"  # pyproject.toml says the same, and a test keeps them equal


def _read(source: str) -> str:
    data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError(f"{source} is UTF-16 text. Save it as UTF-8 first")
    text = data.decode("utf-8", "replace")
    # A file is read with universal newlines. A pipe is left as it came.
    return text if source == "-" else text.replace("\r\n", "\n").replace("\r", "\n")


def _read_exact(name: str) -> tuple[str, str]:
    """Text to be edited and written back, with its line ending. Refuses what it could not restore."""
    path = Path(name)
    if name != "-" and path.is_symlink():
        raise ValueError(f"{name} is a symlink; nothing was written. Name the real file")
    try:
        text = (sys.stdin.buffer.read() if name == "-" else path.read_bytes()).decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{name} is not UTF-8 text (byte {error.start}); nothing was written") from error
    crlf = text.count("\r\n")
    endings = {"\r\n": crlf, "\n": text.count("\n") - crlf, "\r": text.count("\r") - crlf}
    used = [ending for ending, times in endings.items() if times]
    if len(used) > 1:
        raise ValueError(f"{name} mixes line endings; nothing was written. Make them all the same first")
    ending = used[0] if used else "\n"
    return text.replace(ending, "\n"), ending


def _note(text: str) -> None:
    print(text, file=sys.stderr)


def _prices(args: argparse.Namespace) -> fare.Prices:
    return fare.Prices(miss=args.miss, hit=args.hit, output=args.output)


OUT_OF_STEP = 3  # the exit code for a handoff whose result is not the sender's state

# --- commands -----------------------------------------------------------------------------------


def cmd_profile(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    sessions = load(args.paths, _note)
    if not sessions:
        _note("no transcript events found")
        return 2
    sessions, inferred = infer_senders(sessions)
    result = profile(
        sessions, count, prices=_prices(args), ttl=args.ttl or None, open_probability=args.open_probability
    )
    if args.save:
        merkle.write_atomic(Path(args.save), json.dumps(summary(result), indent=2).encode())
    if args.json:
        print(json.dumps(summary(result), indent=2))
    else:
        text = report(result, sessions, top=args.top, min_saving=args.min_saving)
        if args.baseline:
            text += "\n" + progress(json.loads(_read(args.baseline)), summary(result))
        print(text, end="")
        _note(f"[this report is {count(text):,} tokens]")
    if inferred:
        _note(f"[{inferred} incoming messages matched to the bot that wrote them]")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    result = triage(parse_usage(_read(args.file)), cover=args.cover, most=args.most)
    print(triage_report(result), end="")
    return 0


def cmd_fleet(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    routines = load_routines(args.file)
    pricing = Pricing(_prices(args), count)
    evidence = gather_evidence(load(args.transcripts, _note), pricing) if args.transcripts else None
    print(fleet_report(routines, audit_fleet(routines, count, evidence), top=args.top), end="")
    return 0


def cmd_surface(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    if args.against:
        if len(args.paths) != 1:
            _note("--against compares one catalogue with its earlier version")
            return 2
        print(compare_catalogs(_read(args.against), _read(args.paths[0]), count))
        return 0
    sessions = load(args.transcripts, _note) if args.transcripts else []
    if args.agent:
        sessions = [s for s in sessions if s.agent == args.agent]
        if not sessions:
            _note(f"no transcripts for {args.agent}")
            return 2
    if silent := sum(not session.calls for session in sessions):
        _note(f"{silent} transcripts without a reply from the bot are not counted as sessions")
    result = audit_surface(load_catalog(args.paths), count, sessions, prices=_prices(args))
    print(surface_report(result, top=args.top), end="")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    failed = False
    for name in args.files:
        text, ending = _read_exact(name) if args.write else (_read(name), "\n")
        # With "- --write" stdout is the rewritten prompt and nothing else.
        say = _note if args.write and name == "-" else print
        mark = "\ufeff" if text.startswith("\ufeff") else ""  # Windows editors write one; it must stay first
        text = text.removeprefix(mark)
        if args.against:
            gap = compare(_read(args.against), text, count)
            if gap is None:
                say(f"{name}: byte-identical to {args.against}")
                continue
            failed = True
            say(f"{name}:{gap.line}: diverges. {gap.cached_tokens:,} of {gap.tokens:,} tokens stay cached.")
            say(f"  was: {gap.before}\n  now: {gap.after}")
            continue
        result = lint(text, count)
        failed |= bool(result.findings)
        say(
            f"{name}: cache stability {result.stability:.2f}, {result.stability_after:.2f} after the rewrite ({result.tokens:,} tokens)"
        )
        for finding in result.findings:
            say(
                f"  L{finding.line} {finding.rule}: {finding.text!r}. {finding.why} ({finding.tokens_behind:,} tokens behind it)"
                + (f". --write leaves it here: {finding.stays}" if finding.stays else "")
            )
        if args.write and name == "-":
            sys.stdout.flush()
            sys.stdout.buffer.write((mark + result.layout.replace("\n", ending)).encode())
            sys.stdout.buffer.flush()
        elif args.write and result.layout != text:
            merkle.write_atomic(Path(name), (mark + result.layout.replace("\n", ending)).encode())
            _note(f"rewrote {name}")
    return 1 if failed and args.check else 0


def cmd_logs(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    text = _read(args.file)
    source = args.file
    if args.file == "-" and args.hold:
        # Piped logs have no path, so keep the raw text where the receipt can point to it.
        hold = merkle.CargoHold(Path(args.hold) / "cargo")
        source = str(hold.path(hold.put(text)))
    result = distill_log(text, count, source=source)
    print(result.text, end="" if result.text.endswith("\n") else "\n")
    _note(f"[{result.reason}: {result.raw_tokens:,} -> {result.tokens:,} tokens, {result.reduction:.1%} less]")
    return 0


def cmd_manifest(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    result = ProjectGraph(args.root).slice(args.focus, args.budget, count)
    print(result.text, end="")
    _note(f"[{len(result.graph.nodes)} files in {result.tokens:,} tokens, budget {args.budget:,}]")
    for warning in result.graph.notes():
        _note(warning)
    if result.over_budget:
        _note("over budget: the required part alone does not fit. Raise --budget or narrow --focus.")
        return 1
    return 0


def _load_state(source: str) -> dict[str, merkle.Json]:
    state = json.loads(_read(source))
    if not isinstance(state, dict):
        raise merkle.HandoffError("a handoff state must be a JSON object")
    return state


def cmd_handoff(args: argparse.Namespace) -> int:
    count = TokenCounter(args.counter)
    hold = merkle.CargoHold(Path(args.hold) / "cargo")
    ledger = merkle.Ledger(Path(args.hold))
    if args.action == "open":
        print(hold.get(args.source), end="")
        return 0
    if args.action == "send":
        state = merkle.stow(_load_state(args.source), hold, count, args.inline_limit)
        base = None if args.keyframe else ledger.load(args.channel, "sent")
        envelope = merkle.seal(base, state, count, ask=args.ask)
        text = merkle.canonical(envelope)
        print(text)
        ledger.save(args.channel, "sent", state)
        _note(f"[{envelope['kind']}, {count(text):,} tokens; the whole state is {count(merkle.canonical(state)):,}]")
        return 0
    envelope = json.loads(_read(args.source))
    state, exact = merkle.open_envelope(envelope, ledger.load(args.channel, "received"), merge=args.merge)
    ledger.save(args.channel, "received", state)
    status = "verified" if exact else "merged, does NOT match the sender"
    print(json.dumps(state, indent=2, ensure_ascii=False) if args.full else f"{merkle.root(state)} {status}")
    if exact:
        return 0
    _note(
        f"merged {merkle.changed_paths(envelope['ops'])}. The sender holds {str(envelope['next'])[:16]!r}, you hold "
        f"{merkle.root(state)}. Changes from a skipped update may be missing. Ask for handoff send --keyframe to get in step."
    )
    return OUT_OF_STEP


def cmd_route(args: argparse.Namespace) -> int:
    prices = _prices(args)
    if args.question == "delegate":
        verdict = fare.delegation(
            hub_context=args.hub_context,
            hub_calls_after=args.calls_after,
            work_calls=args.work_calls,
            raw_output=args.raw_output,
            bootstrap=args.bootstrap,
            report=args.report,
            worker_price=args.worker_price,
            q=args.survival,
            prices=prices,
        )
        print(
            f"{verdict.verdict}: inline costs {verdict.inline:,.0f}, delegated {verdict.delegated:,.0f} uncached-token units"
        )
    elif args.question == "ship":
        choice = fare.ship_or_point(
            args.body,
            fare.Receiver("receiver", args.calls, args.context, args.open_probability),
            opened_fraction=args.opened_fraction,
            q=args.survival,
            prices=prices,
        )
        print(
            f"{choice.verdict}: ship {choice.ship:,.0f}, point {choice.point:,.0f} units; point wins below {choice.threshold:.0%} opened"
        )
    elif args.question == "evict":
        needed = fare.eviction_calls(args.removed, args.digest, args.suffix, args.survival, prices)
        print(f"remove it if more than {needed:.1f} calls remain")
    else:
        jobs = []
        for spec in args.jobs:
            try:
                name, weight, tau = spec.rsplit(":", 2)
                jobs.append(fare.Job(name, float(weight), float(tau)))
            except ValueError:
                _note(f"expected NAME:WEIGHT:TAU, got {spec!r}")
                return 2
        for name, tokens in fare.allocate_budget(jobs, args.budget).items():
            print(f"{name}: {tokens:,.0f}" + ("  (do not start)" if tokens < 1 else ""))
    return 0


def cmd_benchmark(options: list[str]) -> int:
    script = Path(__file__).resolve().parent.parent / "benchmarks" / "run_benchmarks.py"
    if Path(__file__).resolve().parent.name != "scripts" or not script.is_file():
        _note("error: the benchmarks are in the repository, not in the installed package. Run this from a clone.")
        return 2
    sys.argv = [str(script), *options]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as finished:
        return int(finished.code or 0)
    return 0


# --- parser ------------------------------------------------------------------------------------------


def _add_prices(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("prices, US dollars per million tokens (defaults: grok-4.7 list)")
    group.add_argument("--miss", type=float, default=fare.GROK_4_7.miss, help="uncached input")
    group.add_argument("--hit", type=float, default=fare.GROK_4_7.hit, help="cached input")
    group.add_argument("--output", type=float, default=fare.GROK_4_7.output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stowaway", description="Find the tokens riding free in your agent team, and put them off."
    )
    parser.add_argument("--version", action="version", version=f"stowaway {VERSION}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--counter", choices=("auto", "estimate", "tiktoken"), default="auto")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("profile", parents=[common], help="price a team's transcripts and rank the fixes")
    p.add_argument("paths", nargs="+", help=".jsonl, .json or .md transcripts, or folders of them")
    p.add_argument(
        "--ttl", type=float, default=300.0, help="seconds an idle cache is assumed to survive; 0 means it never expires"
    )
    p.add_argument("--open-probability", type=float, default=0.5, help="chance a teammate opens a pointer")
    p.add_argument("--min-saving", type=float, default=0.05, help="below this share, print one line")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--json", action="store_true")
    p.add_argument("--save", help="write the profile here, to use as a baseline later")
    p.add_argument("--baseline", help="a profile saved earlier; shows which kinds of waste fell")
    _add_prices(p)
    p.set_defaults(run=cmd_profile)

    p = commands.add_parser("triage", help="choose which bots to audit from a usage breakdown")
    p.add_argument("file", nargs="?", default="-", help="text from CheckSubscriptionUsage; - for stdin")
    p.add_argument("--cover", type=float, default=0.6, help="stop once this share of usage is covered")
    p.add_argument("--most", type=int, default=3, help="never pick more bots than this")
    p.set_defaults(run=cmd_triage)

    p = commands.add_parser("fleet", parents=[common], help="find routines that poll, repeat, or wake for nothing")
    p.add_argument("file", help="JSON list of routines: bot, name, prompt, and cron, every_minutes or event")
    p.add_argument("--transcripts", nargs="+", help="adds the cost and yield of each routine")
    p.add_argument("--top", type=int, default=10)
    _add_prices(p)
    p.set_defaults(run=cmd_fleet)

    p = commands.add_parser("surface", parents=[common], help="weigh tool definitions and skill descriptions")
    p.add_argument("paths", nargs="+", help="tool catalogues (.json), SKILL.md files, or folders of skills")
    p.add_argument("--transcripts", nargs="+", help="shows which tools are really used")
    p.add_argument("--agent", help="use only this bot's transcripts")
    p.add_argument("--against", help="an earlier copy of the catalogue, to find what broke the cache")
    p.add_argument("--top", type=int, default=10)
    _add_prices(p)
    p.set_defaults(run=cmd_surface)

    p = commands.add_parser("lint-cache", parents=[common], help="find text that breaks prompt caching")
    p.add_argument("files", nargs="+", help="prompts, skills, or routine instructions; - for stdin")
    p.add_argument("--against", help="an earlier version, to measure the real divergence")
    p.add_argument("--write", action="store_true", help="move volatile lines to the end, in place")
    p.add_argument("--check", action="store_true", help="exit 1 if anything is found, for CI")
    p.set_defaults(run=cmd_lint)

    p = commands.add_parser("distill-logs", parents=[common], help="collapse a build or test log")
    p.add_argument("file", nargs="?", default="-")
    p.add_argument("--hold", help="keep a piped log in this folder so the digest can point to it")
    p.set_defaults(run=cmd_logs)

    p = commands.add_parser("distill-manifest", parents=[common], help="slice a project at the right level of detail")
    p.add_argument("root")
    p.add_argument("--focus", nargs="*", default=[], help="files you are about to work on")
    p.add_argument("--budget", type=int, default=4000, help="tokens")
    p.set_defaults(run=cmd_manifest)

    p = commands.add_parser("handoff", parents=[common], help="send only what changed, with proof")
    p.add_argument("action", choices=("send", "receive", "open"))
    p.add_argument("source", nargs="?", default="-", help="state file, envelope file, or cargo hash for open")
    p.add_argument("--channel", default="main", help="one name per sender and receiver pair")
    p.add_argument("--hold", default=".stowaway", help="folder the team shares, under one user account")
    p.add_argument("--inline-limit", type=int, default=400, help="longer strings become pointers")
    p.add_argument("--keyframe", action="store_true", help="send the whole state, after a base mismatch")
    p.add_argument("--ask", default="", help="what you want the receiver to do")
    p.add_argument("--full", action="store_true", help="print the resulting state after receive")
    p.add_argument(
        "--merge", action="store_true", help="receive a delta cut from another state; not verified, and exits 3"
    )
    p.set_defaults(run=cmd_handoff)

    p = commands.add_parser("route", help="decide: delegate, ship, evict, or budget")
    questions = p.add_subparsers(dest="question", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--survival", type=float, default=1.0, help="chance the cache survives to the next call")
    _add_prices(shared)
    q = questions.add_parser("delegate", parents=[shared], help="do it here, or spawn a worker?")
    q.add_argument("--hub-context", type=int, required=True)
    q.add_argument("--calls-after", type=int, required=True, help="calls the hub still makes afterwards")
    q.add_argument("--work-calls", type=int, required=True)
    q.add_argument("--raw-output", type=int, required=True, help="tokens of tool output the work produces")
    q.add_argument("--bootstrap", type=int, default=8000, help="worker system prompt plus brief")
    q.add_argument("--report", type=int, default=300)
    q.add_argument("--worker-price", type=float, default=1.0, help="worker model price over hub model price")
    q = questions.add_parser("ship", parents=[shared], help="paste a body, or send a pointer?")
    q.add_argument("--body", type=int, required=True)
    q.add_argument("--calls", type=int, required=True, help="calls the receiver makes after receipt")
    q.add_argument("--context", type=int, default=20_000, help="receiver's current context")
    q.add_argument("--open-probability", type=float, default=0.5)
    q.add_argument("--opened-fraction", type=float, default=1.0)
    q = questions.add_parser("evict", parents=[shared], help="remove old context, or keep the cache?")
    q.add_argument("--removed", type=int, required=True)
    q.add_argument("--digest", type=int, default=0)
    q.add_argument("--suffix", type=int, required=True, help="tokens after the removed part")
    q = questions.add_parser("budget", parents=[shared], help="split a token budget across jobs")
    q.add_argument("--budget", type=float, required=True)
    q.add_argument("jobs", nargs="+", metavar="NAME:WEIGHT:TAU")
    p.set_defaults(run=cmd_route)

    p = commands.add_parser(
        "benchmark", help="run the reproducible benchmarks; takes --write, or --check with --estimate-only"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    # argparse.REMAINDER will not accept a leading option, so hand "benchmark --check" over whole.
    passed_on = arguments[1:] if arguments[:1] == ["benchmark"] else None
    args = build_parser().parse_args(arguments[:1] if passed_on is not None else arguments)
    try:
        return cmd_benchmark(passed_on) if passed_on is not None else args.run(args)
    except merkle.BaseMismatch as error:
        _note(
            f"base mismatch: {error}. Nothing was changed. Receive the update you skipped, "
            "or ask the sender to run handoff send --keyframe."
        )
        return OUT_OF_STEP
    except merkle.Conflict as error:
        _note(f"conflict: {error}. Nothing was changed.")
        return 1
    except json.JSONDecodeError as error:
        _note(f"error: not JSON: {error}")
        return 2
    except (OSError, ValueError, RuntimeError) as error:  # includes TranscriptError, HandoffError
        if isinstance(error, BrokenPipeError):
            # The reader closed early, as `head` does. Silence Python's second complaint at exit.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return 0
        _note(f"error: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
