#!/usr/bin/env python3
"""The separate synthetic battle test behind BATTLE_TEST.md.

    python3 benchmarks/run_battle.py                  print the results
    python3 benchmarks/run_battle.py --check          fail if BATTLE_TEST.md says anything else
    python3 benchmarks/run_battle.py --keep FOLDER    also keep the generated files

It was written by this project, apart from benchmarks/fixtures.py: it has its own seed and generators
and imports nothing from there. Every workload is generated in a temporary folder and goes through
the command line a user would run. No language model runs and nothing is sent anywhere.

The published numbers are tiktoken counts, so --check needs tiktoken. Without it the built-in
estimate is used and the numbers differ.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "benchmarks" / "BATTLE_TEST.md"
sys.path.insert(0, str(ROOT / "scripts"))

from surface_audit import audit_surface, load_catalog  # noqa: E402
from tokens import TokenCounter  # noqa: E402
from transcripts import infer_senders, load  # noqa: E402
from waste_profiler import profile  # noqa: E402

COUNT = TokenCounter()
COUNTER = "tiktoken" if COUNT.name.startswith("tiktoken") else "estimate"
BT = chr(96)
SESSIONS = (1, 2, 3, 4, 5, 6, 8, 10, 20)


def run(folder: Path, command: str, *args: str, counter: bool = True) -> subprocess.CompletedProcess[str]:
    """Run one command inside folder. Paths are relative, so where the folder is cannot change a count."""
    options = ["--counter", COUNTER] if counter else []
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "cli.py"), command, *options, *args],
        text=True, encoding="utf-8", capture_output=True, cwd=folder,
    )  # fmt: skip


def smaller(before: float, after: float) -> str:
    return f"{(1 - after / before) * 100:.2f}%"


def expect(condition: object, what: str) -> None:
    if not condition:
        raise SystemExit(f"battle test failed: {what}")


# --- 1. a heavy CI failure log ------------------------------------------------------------------------

PLANTED = [
    "src/checkout/CartTotal.ts(88,17): error TS2322: Type 'string' is not assignable to type 'number'.",
    "error[E0382]: borrow of moved value: " + BT + "invoice" + BT,
    "E       AssertionError: assert 3 == 4",
    "/usr/bin/ld: ledger.o: in function " + BT + "post_entry': undefined reference to " + BT + "journal_commit'",
    "CRITICAL: database migration checksum mismatch",
    "Segmentation fault (core dumped)",
    "ERROR 4 tests failed, 0 warnings",
    "Process exited with code 1",
]


def ci_log() -> str:
    rng = random.Random(20261227)
    lines = []
    services = ["web", "api", "worker", "billing", "gateway"]
    while len(lines) < 4460:
        kind = rng.randrange(6)
        i = len(lines)
        if kind == 0:
            lines.append("npm http fetch GET 200 https://registry.npmjs.org/pkg-%d/-/pkg-%d.tgz %dms (cache hit)" % (i % 40, i % 40, rng.randint(20, 400)))
        elif kind == 1:
            lines.append("#%d [build] sha256:%012x %s [%s] %dMB/%dMB" % (rng.randint(1, 28), rng.randrange(16**12), rng.choice(["Downloading", "Extracting", "Pull complete"]), rng.choice(["====>", "=========>", "===================="]), rng.randint(1, 90), rng.randint(90, 200)))
        elif kind == 2:
            lines.append("   Compiling %s v%d.%d.%d" % (rng.choice(["serde", "tokio", "hyper", "ledger-core", "billing-rs"]), rng.randint(0, 2), rng.randint(0, 20), rng.randint(0, 9)))
        elif kind == 3:
            lines.append("[%s] step %d: built module src/%s/mod_%d.ts in %dms" % (rng.choice(services), i % 17, rng.choice(services), i % 90, rng.randint(3, 80)))
        elif kind == 4:
            lines.append("tests/test_%s_%d.py::test_case_%d PASSED [%d%%]" % (rng.choice(["ledger", "invoice", "refund", "cart"]), i % 30, i % 12, rng.randint(1, 99)))
        else:
            lines.append("Docker: layer %d CACHED sha256:%016x" % (i % 50, rng.randrange(16**16)))

    blocks = {
        1: [
            PLANTED[1],
            "  --> src/ledger.rs:42:18",
            "   |",
            "42 |     let posted = invoice;",
            "   |                  ------- value moved here",
            "43 |     audit(invoice);",
            "   |           ^^^^^^^ value borrowed here after move",
        ],
        2: [
            "=================================== FAILURES ===================================",
            "______________________________ test_refund_total _______________________________",
            "    def test_refund_total():",
            ">       assert refund.total == 4",
            PLANTED[2],
            "tests/test_refund.py:41: AssertionError",
        ],
    }
    positions = [420, 980, 1510, 2100, 2680, 3220, 3770, 4310]
    for pos, idx in sorted(zip(positions, range(8), strict=True), reverse=True):
        block = blocks.get(idx, [PLANTED[idx]])
        lines[pos:pos] = block

    while len(lines) < 4500:
        lines.append("   Compiling filler-crate v0.1.%d" % len(lines))
    if len(lines) > 4500:
        planted_set = set(PLANTED)
        extra = len(lines) - 4500
        kept = []
        removed = 0
        for ln in lines:
            if removed < extra and ln not in planted_set and "PASSED" in ln:
                removed += 1
                continue
            kept.append(ln)
        lines = kept
    return "\n".join(lines) + "\n"


def battle_log(folder: Path) -> list[str]:
    text = ci_log()
    (folder / "ci-failure.log").write_text(text, encoding="utf-8")
    done = run(folder, "distill-logs", "ci-failure.log")
    kept = sum(line in done.stdout for line in PLANTED)
    expect(done.returncode == 0 and "audit passed" in done.stderr, f"the digest: {done.stderr}")
    before, after = COUNT(text), COUNT(done.stdout)
    lines = text.count("\n")
    return [
        f"1. CI failure log, {lines:,} lines, {BT}distill-logs{BT}", f"{before:,} tokens", f"{after:,} tokens",
        smaller(before, after), f"{kept} of {len(PLANTED)} planted failures kept verbatim, audit passed",
    ]  # fmt: skip


# --- 2. a 120-file project ----------------------------------------------------------------------------

FOCUS = "src/billing/LedgerService.ts"
COUPLED = [
    "src/api/checkout.ts",
    "src/billing/InvoiceWriter.ts",
    "src/billing/RefundService.ts",
    "src/reports/LedgerExport.ts",
    "src/admin/AdjustBalance.ts",
    "tests/ledger.test.ts",
]


def ts_body(name, imports, n=40):
    rows = ["import { %s } from '%s';" % (imp.split("/")[-1].replace(".ts", ""), imp) for imp in imports]
    rows.append("export class %s {" % name)
    for i in range(n):
        rows.append("  method%d(amount: number, currency: string): number {" % i)
        rows.append("    const scaled = amount * %d + currency.length;" % (i + 1))
        rows.append("    return scaled > 0 ? scaled : 0;")
        rows.append("  }")
    rows.append("}")
    return "\n".join(rows) + "\n"


def make_project(proj: Path) -> None:
    def write(rel: str, body: str) -> None:
        path = proj / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    write(FOCUS, ts_body("LedgerService", [], 55) + "\nexport function postLedger(entry: string): void {\n  // mutate ledger rows\n}\n")
    coupled_imports = {
        "src/api/checkout.ts": "../billing/LedgerService",
        "src/billing/InvoiceWriter.ts": "./LedgerService",
        "src/billing/RefundService.ts": "./LedgerService",
        "src/reports/LedgerExport.ts": "../billing/LedgerService",
        "src/admin/AdjustBalance.ts": "../billing/LedgerService",
        "tests/ledger.test.ts": "../src/billing/LedgerService",
    }
    for rel, imp in coupled_imports.items():
        name = Path(rel).stem.replace(".", "_")
        body = ts_body(name, [imp], 28)
        body += "\nexport function touch_%s() {\n  postLedger('mutate');\n}\n" % name
        write(rel, body)

    files_made = 1 + len(COUPLED)
    idx = 0
    while files_made < 120:
        bucket = idx % 5
        if bucket == 0:
            rel = "src/services/Service%03d.ts" % idx
            imps = ["./Service%03d" % ((idx + 1) % 40)] if idx % 3 == 0 else []
            write(rel, ts_body("Service%03d" % idx, imps, 22))
        elif bucket == 1:
            rel = "workers/worker_%03d.py" % idx
            rows = ['"""worker %d"""' % idx, "import json", "from pathlib import Path", ""]
            for i in range(30):
                rows.append("def step_%d(payload: dict) -> dict:" % i)
                rows.append("    payload['n'] = payload.get('n', 0) + %d" % i)
                rows.append("    return payload")
            write(rel, "\n".join(rows) + "\n")
        elif bucket == 2:
            rel = "game/scenes/scene_%03d.tscn" % idx
            rows = ["[gd_scene format=3]", "", '[node name="Scene%d" type="Node2D"]' % idx]
            for i in range(18):
                rows.append('[node name="Child%d" type="Sprite2D" parent="."]' % i)
                rows.append("position = Vector2(%d, %d)" % (i, i * 2))
            write(rel, "\n".join(rows) + "\n")
        elif bucket == 3:
            rel = "game/scripts/actor_%03d.gd" % idx
            rows = ["extends Node2D", "var speed := %d.0" % (idx % 9 + 1)]
            for i in range(24):
                rows.append("func tick_%d(delta: float) -> void:" % i)
                rows.append("    position.x += speed * delta * %d" % i)
            write(rel, "\n".join(rows) + "\n")
        else:
            if idx % 2 == 0:
                rel = "game/shaders/shader_%03d.gdshader" % idx
                write(rel, "shader_type canvas_item;\n" + "\n".join("uniform float k%d = %d.0;" % (i, i) for i in range(20)) + "\nvoid fragment() { COLOR = vec4(k1, k2, k3, 1.0); }\n")
            else:
                rel = "config/shared_%03d.json" % idx
                write(rel, json.dumps({"name": "shared-%d" % idx, "flags": {"f%d" % i: i % 2 == 0 for i in range(25)}, "paths": ["src/services/Service%03d.ts" % i for i in range(8)]}, indent=2) + "\n")
        files_made += 1
        idx += 1


def battle_project(folder: Path) -> list[str]:
    make_project(folder / "project120")
    files = sorted(p for p in (folder / "project120").rglob("*") if p.is_file())
    whole = "\n".join(
        f"===== {p.relative_to(folder / 'project120').as_posix()} =====\n" + p.read_text(encoding="utf-8") for p in files
    )
    done = run(folder, "distill-manifest", "--focus", FOCUS, "--budget", "4000", "project120")
    named = sum(path in done.stdout for path in COUPLED)
    before, after = COUNT(whole), COUNT(done.stdout)
    expect(done.returncode == 0 and after <= 4000, f"the slice: {done.stderr}")
    return [
        f"2. {len(files)}-file project, {BT}distill-manifest --focus{BT}", f"{before:,} tokens", f"{after:,} tokens",
        smaller(before, after), f"{named} of {len(COUPLED)} coupled files named, under the 4,000-token budget",
    ]  # fmt: skip


# --- 3. twenty handoffs between four bots ---------------------------------------------------------------


def sprint_states() -> list[dict[str, Any]]:
    bots = ["chief", "programmer", "qa", "security"]
    state = {
        "sprint": "billing-hardening",
        "owner": "chief",
        "status": "in_progress",
        "branch": "sprint/ledger-fixes",
        "base_commit": "a1b2c3d4",
        "tasks": [{"id": "T%02d" % i, "title": "task %d" % i, "owner": bots[i % 4], "state": "open"} for i in range(1, 9)],
        "prs": [{"id": 100 + i, "title": "PR %d" % i, "state": "draft"} for i in range(1, 5)],
        "findings": [],
        "tests": {"passed": 120, "failed": 0, "skipped": 2},
        "files": ["src/billing/file_%d.ts" % i for i in range(6)],
        "risks": ["migration window", "cache stampede"],
        "decisions": ["keep ledger append-only"],
        "blockers": [],
        "reviewers": {"qa": "pending", "security": "pending"},
        "env": "staging",
        "release": "0.4.0",
        "notes": "sprint state only; no conversation",
    }
    for i in range(40 - len(state)):
        state["meta_%02d" % i] = "value-%d" % i
    states = []
    for turn in range(1, 21):
        sender = bots[(turn - 1) % 4]
        receiver = bots[turn % 4]
        state["status"] = "turn-%d-%s-to-%s" % (turn, sender, receiver)
        state["owner"] = receiver
        tid = (turn - 1) % 8
        state["tasks"][tid]["state"] = "done" if turn % 3 == 0 else "in_progress"
        if turn % 2 == 0:
            state["findings"].append({"by": sender, "turn": turn, "note": "finding at turn %d" % turn})
        state["tests"]["passed"] = 120 + turn
        if turn % 5 == 0:
            state["prs"][turn % 4]["state"] = "ready"
        state["base_commit"] = "c0ffee%02d" % turn
        states.append(json.loads(json.dumps(state)))
    return states


def battle_handoff(folder: Path) -> list[str]:
    before = after = verified = exact = 0
    states = sprint_states()
    for turn, state in enumerate(states, 1):
        text = json.dumps(state, indent=2) + "\n"
        (folder / f"state-{turn:02}.json").write_text(text, encoding="utf-8")
        first = ["--keyframe"] if turn == 1 else []
        replies = []
        # The same exchange twice: once to read "verified", once to read the rebuilt state.
        for channel, full in (("sprint", []), ("sprint-full", ["--full"])):
            where = ["--channel", channel, "--hold", "hold"]
            sent = run(folder, "handoff", *first, *where, "send", f"state-{turn:02}.json")
            (folder / f"{channel}-{turn:02}.json").write_text(sent.stdout, encoding="utf-8")
            replies.append(run(folder, "handoff", *full, *where, "receive", f"{channel}-{turn:02}.json"))
        verified += replies[0].returncode == 0 and replies[0].stdout.strip().endswith("verified")
        exact += json.loads(replies[1].stdout) == state
        before += COUNT(text)
        after += COUNT((folder / f"sprint-{turn:02}.json").read_text(encoding="utf-8"))
    # A receiver that skips an update must be told so.
    where = ["--channel", "skip", "--hold", "hold"]
    for turn in (1, 2, 3):
        sent = run(folder, "handoff", *(["--keyframe"] if turn == 1 else []), *where, "send", f"state-{turn:02}.json")
        (folder / f"skip-{turn}.json").write_text(sent.stdout, encoding="utf-8")
        if turn != 2:
            last = run(folder, "handoff", *where, "receive", f"skip-{turn}.json")
    expect(last.returncode == 3 and "verified" not in last.stdout, "a skipped update was not refused")
    expect(verified == exact == len(states), f"{verified} verified, {exact} exact")
    return [
        f"3. {len(states)} handoffs of a {len(states[0])}-key state, {BT}handoff{BT}", f"{before:,} tokens", f"{after:,} tokens",
        smaller(before, after), f"{verified} of {len(states)} received as verified and rebuilt exactly",
    ]  # fmt: skip


# --- 4. five cache-busting prompts ------------------------------------------------------------------------


def stable_body(title, paragraphs):
    rows = ["# " + title, "", "You are a careful operations agent. Follow the standing rules below on every run.", ""]
    topics = ["inbox", "queue", "deploy", "ledger", "catalogue"]
    for i in range(paragraphs):
        rows.append(
            "Rule %d. Check the %s for items that need a decision. "
            "Record the outcome in the run log, keep customer wording unchanged, and do not invent facts. "
            "If a check depends on an earlier rule, finish that rule first. Prefer the smallest change that fixes the issue. "
            "When two options are equal, choose the one that is easier to undo." % (i + 1, topics[i % 5])
        )
        rows.append("")
    rows.append("End of standing instructions.")
    return "\n".join(rows) + "\n"


PROMPTS = [
    ("routine-seo.md", "Daily SEO sweep", "Current time: 2026-12-27 07:30:00", "Run id: {{run_id}}", "Queue depth: 14 items waiting"),
    ("routine-inbox.md", "Inbox triage routine", "Current time: 2026-12-27 07:30:00", "run_id={{run_id}}", "Open threads: 9"),
    ("system-builder.md", "Builder system prompt", "Generated at 2026-12-27 07:30:00", "Session {{run_id}}", "Jobs in queue: 3"),
    ("routine-qa.md", "QA nightly routine", "Current time: 2026-12-27 07:30:00", "Request id: {{run_id}}", "Pending reviews: 6"),
    ("routine-security.md", "Security watch routine", "Timestamp: 2026-12-27T07:30:00Z", "Trace {{run_id}}", "Alerts queued: 2"),
]
MODES = (0o664, 0o640, 0o600, 0o644, 0o664)


def battle_prompts(folder: Path) -> list[str]:
    before, shares, fixed = set(), [], 0
    for i, (name, title, *live) in enumerate(PROMPTS):
        text = "\n".join(live) + "\n\n" + stable_body(title, 22 if i % 2 == 0 else 30)
        ending, mark = "\r\n" if i == 1 else "\n", b"\xef\xbb\xbf" if i == 3 else b""
        path = folder / name
        path.write_bytes(mark + text.replace("\n", ending).encode())
        os.chmod(path, MODES[i])

        def prefix(shown: str, live: list[str] = live) -> int:
            """Tokens ahead of the first live value."""
            lines = shown.splitlines()
            return COUNT("\n".join(lines[: next(n for n, line in enumerate(lines) if any(v in line for v in live))]))

        before.add(prefix(text))
        done = run(folder, "lint-cache", "--write", name)
        data = path.read_bytes()
        after = data.decode("utf-8-sig")
        expect(done.returncode == 0 and all(value in after for value in live), f"{name} lost a live value")
        if os.name == "posix":
            expect(stat.S_IMODE(path.stat().st_mode) == MODES[i], f"{name} changed its permissions")
        expect(data.startswith(b"\xef\xbb\xbf") == bool(mark), f"{name} changed its byte-order mark")
        expect(data.count(b"\r\n") == (data.count(b"\n") if i == 1 else 0), f"{name} changed its line endings")
        expect(run(folder, "lint-cache", "--check", name).returncode == 0, f"{name} still fails --check after --write")
        share = 100 * prefix(after) / COUNT(text)
        shares.append(share)
        fixed += share > 90
    expect(before == {0}, "a prompt had a cacheable prefix before the rewrite")
    return [
        f"4. {len(PROMPTS)} cache-busting prompts, {BT}lint-cache --write{BT}", f"0% cacheable prefix on all {len(PROMPTS)}",
        f"{min(shares):.2f}% to {max(shares):.2f}% of each file cacheable", "",
        f"{fixed} of {len(PROMPTS)} prompts fixed and pass {BT}--check{BT}, permissions, CRLF and BOM kept",
    ]  # fmt: skip


# --- 5. a six-bot team, 18 routines and 85 tools ------------------------------------------------------------

USAGE = """Usage by bot and routine, last 7 days
- programmer: 34%
  - nightly build watch: 12%
  - not from a routine: 22%
- chief: 22%
  - morning plan: 6%
  - not from a routine: 16%
- qa: 18%
  - regression poll: 11%
  - not from a routine: 7%
- security: 12%
  - dependency scan: 4%
  - not from a routine: 8%
- writer: 8%
  - content draft: 3%
  - not from a routine: 5%
- ops: 6%
  - queue peek: 4%
  - not from a routine: 2%
"""
bots6 = ["chief", "programmer", "qa", "security", "writer", "ops"]


def big_log(seed, n=180):
    r = random.Random(seed)
    rows = ["CI run started"]
    for i in range(n):
        choice = i % 4
        if choice == 0:
            rows.append("[%02d:%02d:%02d] npm http fetch GET 200 https://registry.npmjs.org/pkg-%d.tgz %dms (cache hit)" % (1, i % 60, i % 60, i % 30, r.randint(10, 200)))
        elif choice == 1:
            rows.append("   Compiling crate_%d v0.%d.%d" % (r.randint(1, 40), r.randint(1, 9), r.randint(0, 9)))
        elif choice == 2:
            rows.append("tests/test_mod_%d.py::test_case_%d PASSED [%d%%]" % (i % 20, i % 9, r.randint(1, 99)))
        else:
            rows.append("Docker: layer %d CACHED sha256:%016x" % (i % 40, r.randrange(16**16)))
        if i % 40 == 0:
            rows.append("src/mod_%d.ts(%d,3): error TS2322: Type 'string' is not assignable to type 'number'." % (i, i + 1))
    rows.append("Process exited with code 1")
    return "\n".join(rows)


def history_blob(seed):
    r = random.Random(seed)
    parts = ["Teammate history relay follows."]
    for i in range(40):
        parts.append("Turn %d: %s said the ledger task is still open and attached the previous plan paragraph %d with file src/billing/LedgerService.ts and decision keep-append-only." % (i, bots6[i % 6], r.randint(1000, 9999)))
    return "\n".join(parts)


def bot_events() -> dict[str, list[dict[str, Any]]]:
    logs = {}
    for b_i, bot in enumerate(bots6):
        events = []
        events.append({"session": bot + "-s1", "agent": bot, "kind": "user", "text": "Start the sprint work for %s." % bot, "ts": "2026-12-21T01:00:00Z"})
        log = big_log(100 + b_i, 220 if bot in ("programmer", "qa") else 90)
        events.append({"session": bot + "-s1", "agent": bot, "kind": "tool", "tool": "shell", "text": log, "ts": "2026-12-21T01:01:00Z"})
        events.append({"session": bot + "-s1", "agent": bot, "kind": "assistant", "text": "I read the build log and will continue.", "ts": "2026-12-21T01:02:00Z"})
        file_text = "export function ledgerPost(row: string) { return row.trim(); }\n" * 80
        for k in range(4):
            events.append({"session": bot + "-s1", "agent": bot, "kind": "tool", "tool": "read", "text": file_text, "ts": "2026-12-21T01:0%d:00Z" % (3 + k)})
            events.append({"session": bot + "-s1", "agent": bot, "kind": "assistant", "text": "Read pass %d complete." % (k + 1), "ts": "2026-12-21T01:0%d:30Z" % (3 + k)})
        sender = bots6[(b_i + 1) % 6]
        events.append({"session": bot + "-s1", "agent": bot, "kind": "relay", "sender": sender, "text": history_blob(200), "ts": "2026-12-21T01:10:00Z"})
        events.append({"session": bot + "-s1", "agent": bot, "kind": "assistant", "text": "Noted the teammate history.", "ts": "2026-12-21T01:11:00Z"})
        events.append({"session": bot + "-s1", "agent": bot, "kind": "tool", "tool": "shell", "text": big_log(300 + b_i, 120), "ts": "2026-12-21T01:12:00Z"})
        for k in range(6):
            events.append({"session": bot + "-s1", "agent": bot, "kind": "assistant", "text": "Continuing step %d on the sprint." % k, "ts": "2026-12-21T01:%d:00Z" % (20 + k)})
            events.append({"session": bot + "-s1", "agent": bot, "kind": "tool", "tool": "shell", "text": "ok step %d" % k, "ts": "2026-12-21T01:%d:10Z" % (20 + k)})
        logs[bot] = events
    return logs


def make_routines() -> list[dict[str, Any]]:
    routines = []
    poll_prompts = [
        "Check the deploy queue and report anything new.",
        "Monitor the inbox and look for customer replies.",
        "Poll the CI status and see whether the build failed.",
    ]
    for i, prompt in enumerate(poll_prompts):
        routines.append({"bot": ["ops", "writer", "qa"][i], "name": "poll-%d" % (i + 1), "prompt": prompt, "every_minutes": 15})
    routines.append({"bot": "chief", "name": "morning-plan", "prompt": "Write the morning plan for the studio and list open decisions.", "cron": "0 9 * * *"})
    routines.append({"bot": "chief", "name": "morning-risks", "prompt": "List overnight risks for the studio and name the owner of each risk.", "cron": "0 9 * * *"})
    others = [
        ("programmer", "weekly-deps", "Review dependency updates once a week and open a note.", "0 10 * * 1"),
        ("qa", "weekly-regression-summary", "Summarise the week's regression results.", "0 16 * * 5"),
        ("security", "weekly-access-review", "Review access changes from the past week.", "0 11 * * 2"),
        ("writer", "weekly-drafts", "Prepare the weekly draft list.", "0 14 * * 3"),
        ("ops", "weekly-capacity", "Summarise capacity for next week.", "0 15 * * 4"),
        ("chief", "friday-retro", "Write the Friday retrospective.", "0 17 * * 5"),
        ("programmer", "release-notes", "Draft release notes when asked.", None),
        ("qa", "flake-review", "Review flaky tests from the last release.", "30 13 * * 2"),
        ("security", "secret-scan-weekly", "Review the weekly secret scan report.", "0 8 * * 1"),
        ("writer", "newsletter", "Draft the weekly newsletter.", "0 12 * * 4"),
        ("ops", "backup-review", "Review backup results for the week.", "0 7 * * 1"),
        ("chief", "partner-notes", "Prepare partner notes for Monday.", "0 8 * * 1"),
        ("programmer", "perf-weekly", "Summarise performance notes for the week.", "0 18 * * 3"),
    ]
    for bot, name, prompt, cron in others:
        rec = {"bot": bot, "name": name, "prompt": prompt}
        if cron is None:
            rec["event"] = True
        else:
            rec["cron"] = cron
        routines.append(rec)
    assert len(routines) == 18, len(routines)
    return routines


def battle_team(folder: Path) -> list[str]:
    (folder / "transcripts").mkdir()
    for bot, events in bot_events().items():
        lines = "\n".join(json.dumps(event) for event in events) + "\n"
        (folder / "transcripts" / f"{bot}.jsonl").write_text(lines, encoding="utf-8")
    (folder / "usage.txt").write_text(USAGE, encoding="utf-8")
    chosen = run(folder, "triage", "usage.txt", counter=False).stdout
    expect("74% of usage" in chosen and all(f"  {bot}: " in chosen for bot in bots6[:3]), f"triage: {chosen}")
    expect(run(folder, "profile", "transcripts").returncode == 0, "profile")
    (folder / "routines.json").write_text(json.dumps(make_routines(), indent=2), encoding="utf-8")
    fleet = run(folder, "fleet", "routines.json").stdout
    expect(fleet.startswith("18 active routines") and fleet.count("wakes 672 times a week") == 3, f"fleet: {fleet}")
    expect("start together: chief/morning-plan and chief/morning-risks" in fleet, f"fleet: {fleet}")

    sessions, _ = infer_senders(load([folder / "transcripts"]))
    result = profile(sessions, COUNT)
    before, after = result.before.input_tokens, result.after.input_tokens
    cost = (result.before.dollars, result.after_dollars)
    return [
        f"5. {len(bots6)}-bot team replay, {BT}profile{BT}", f"{before:,.0f} input tokens re-read", f"{after:,.0f} input tokens re-read",
        smaller(before, after), f"list-price replay cost ${cost[0]:.4f} to ${cost[1]:.4f}, {smaller(*cost)} less",
    ]  # fmt: skip


def make_tools() -> list[dict[str, Any]]:
    servers = ["github", "drive", "calendar", "stripe", "analytics"]
    tools = []
    for i in range(85):
        server = servers[i % len(servers)]
        tools.append({
            "name": "%s_tool_%02d" % (server, i),
            "description": (
                "Perform operation %d on the %s service. Accepts a resource identifier, an optional filter, and a page size. "
                "Returns the matching records with timestamps and owner fields. "
                "Use this when the agent needs to inspect or update %s records during a task." % (i, server, server)
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Resource identifier"},
                    "filter": {"type": "string", "description": "Optional filter expression"},
                    "limit": {"type": "integer", "description": "Page size"},
                },
            },
        })
    return tools


def tool_session(called: list[str], number: int) -> str:
    ev = [{"session": "tools-s1", "agent": "programmer", "kind": "user", "text": "Use the connected tools.", "ts": "2026-12-22T02:00:00Z"}]
    for i, name in enumerate(called):
        ev.append({"session": "tools-s1", "agent": "programmer", "kind": "assistant", "text": "Calling %s." % name, "ts": "2026-12-22T02:%02d:00Z" % i})
        ev.append({"session": "tools-s1", "agent": "programmer", "kind": "tool", "tool": name, "text": "%s returned 3 records." % name, "ts": "2026-12-22T02:%02d:10Z" % i})
    for k in range(8):
        ev.append({"session": "tools-s1", "agent": "programmer", "kind": "assistant", "text": "Follow-up %d." % k, "ts": "2026-12-22T03:%02d:00Z" % k})
    return "".join(json.dumps({**event, "session": f"tools-s{number}"}) + "\n" for event in ev)


def battle_surface(folder: Path) -> tuple[list[list[str]], str]:
    """How many of 14 tools, called in every session, are left loaded as sessions accumulate."""
    tools = make_tools()
    called = [str(tool["name"]) for tool in tools[:14]]
    (folder / "tools.json").write_text(json.dumps({"tools": tools}, indent=2), encoding="utf-8")
    items = load_catalog([folder / "tools.json"])
    rows, thresholds = [], ""
    for sessions in SESSIONS:
        logs = folder / f"tool-transcripts-{sessions}"
        logs.mkdir()
        for number in range(1, sessions + 1):
            (logs / f"s{number:02}.jsonl").write_text(tool_session(called, number), encoding="utf-8")
        result = audit_surface(items, COUNT, load([logs]))
        deferred = {verdict.item.name for verdict in result.deferred}
        shown = run(folder, "surface", "tools.json", "--transcripts", logs.name).stdout
        expect(f"Load {len(deferred)} on demand" in shown, f"surface: {shown[:400]}")
        rows.append([str(sessions), f"{len(called) - len(deferred & set(called))} of 14", f"{len(deferred - set(called))} of 71"])
        if sessions == 1:
            edges = [verdict.threshold for verdict in result.verdicts if verdict.item.name in called]
            thresholds = f"{min(edges):.0%} to {max(edges):.0%}"
    return rows, thresholds


# --- all of it ------------------------------------------------------------------------------------------------


def table(rows: list[list[str]]) -> str:
    return "\n".join("| " + " | ".join(row) + " |" for row in rows).replace("|  |", "| |")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="compare with BATTLE_TEST.md")
    parser.add_argument("--keep", type=Path, metavar="FOLDER", help="generate the workloads here and keep them")
    args = parser.parse_args()
    if args.check and COUNTER != "tiktoken":
        print("--check compares tiktoken counts, and tiktoken is not installed", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as temporary:
        folder = args.keep or Path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            print(f"{folder} is not empty", file=sys.stderr)
            return 2
        battles = (battle_log, battle_project, battle_handoff, battle_prompts, battle_team)
        scenarios = table([battle(folder) for battle in battles])
        rows, thresholds = battle_surface(folder)
    surface = table(rows)
    print(f"Counted with {COUNT.name}.\n\n{scenarios}\n")
    print(f"Sessions, called tools kept loaded, uncalled tools deferred:\n{surface}\n")
    print(f"Break-even for the 14 called tools after one session: {thresholds}")
    if args.check:
        page = PAGE.read_text(encoding="utf-8")
        missing = [row for row in [*scenarios.splitlines(), *surface.splitlines(), thresholds] if row not in page]
        for row in missing:
            print(f"not in {PAGE.name}: {re.sub(' +', ' ', row)}", file=sys.stderr)
        print("BATTLE_TEST.md matches" if not missing else "BATTLE_TEST.md differs", file=sys.stderr)
        return 1 if missing else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
