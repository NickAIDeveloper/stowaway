<p align="center">
  <img src="docs/assets/hero.jpg" alt="A smiling robot ship's purser in a navy uniform holds up a lantern beside stacked cargo crates, where two glowing amber stowaways are hiding." width="100%">
</p>

# Stowaway

[![Tests](https://github.com/NickAIDeveloper/stowaway/actions/workflows/test.yml/badge.svg)](https://github.com/NickAIDeveloper/stowaway/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero dependencies](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](pyproject.toml)
[![Release](https://img.shields.io/github/v/release/NickAIDeveloper/stowaway)](https://github.com/NickAIDeveloper/stowaway/releases/latest)

**Find the tokens riding free in your agent team, and put them off.**

An agent re-sends its context on every call. A 9,000-token log pasted once and carried for 40 calls is billed like 96,750 fresh tokens at the prices used here, even with a perfect cache. Paste it to three teammates and you pay three more times. Those are stowaways.

Stowaway is a skill, a command line tool, and a Grok Bot that works beside your Chief of Staff. It prices each token's whole trip, charges it to the bot that put it on board, and hands you a smaller replacement, with a stated check of what it kept.

Python 3.10+, standard library only. No proxy, no telemetry, no model calls.

## Contents

- [Quick start](#quick-start)
- [What to say to Stowaway](#what-to-say-to-stowaway)
- [Command line tools](#command-line-tools)
- [Benchmarks (synthetic)](#benchmarks-synthetic)
- [Separate battle test](#separate-battle-test)
- [How it oversees a whole team](#how-it-oversees-a-whole-team)
- [What is different](#what-is-different)
- [What we borrowed vs. what is novel](#what-we-borrowed-vs-what-is-novel)
- [Set up the Grok Bot](#set-up-the-grok-bot)
- [Limits](#limits)
- [Documentation](#documentation)

## Quick start

Clone the tagged release. Python 3.10 or newer is enough. Nothing else is required.

```bash
git clone --branch v0.1.4 --depth 1 https://github.com/NickAIDeveloper/stowaway
cd stowaway
python3 scripts/cli.py benchmark
```

The same commands are available after an install, as `stowaway`:

```bash
python3 -m pip install .
stowaway --help
```

A first pass, once you have the files:

```bash
# Paste in your usage breakdown: which bots are worth reading?
python3 scripts/cli.py triage usage.txt

# What each of them put on board, and what to change
python3 scripts/cli.py profile transcripts/ --save this-week.json

# A failed build, reduced to its evidence
python3 scripts/cli.py distill-logs build.log
```

## What to say to Stowaway

You do not need to learn the commands. Say what you want in plain words, either to the Stowaway bot or to any teammate that has the shared skill. Swap the words in square brackets for your own.

### To the Stowaway bot

**Before major work (pre-flight checkpoint)**

> We're about to start [big job] in [folder]. Review the plan before we spawn workers: what stays in one context, which files each worker needs, and what handoff channels should we use?

**After major work (post-flight review)**

> We just finished [job]. Review what ran, show where tokens were wasted, and give the top 3 fixes for next time.

**Active team oversight**

> Check what each bot is working on this week, run usage triage first, and tell me where wastage is happening and how to fix it.

**Routines and tool hygiene**

> Audit all our routines for polling, duplicates, or empty wakes.

> Check which MCP tools we can lazy-load.

### To any teammate using the skill

> Distill this build log with Stowaway before pasting it.

> Lint this routine prompt with Stowaway so it stops breaking prompt caching.

> Send the QA bot a Stowaway handoff delta instead of our full chat history.

### How often

- **Pre-flight and post-flight:** event-driven, on major jobs only: multi-bot work, large logs or repositories, and new recurring routines. Skip quick single-agent asks.
- **Active agent sweep:** once a week (for example Monday 9:00 AM, local time). Stowaway checks usage and runs `triage`, reads only the top 1 to 3 bots it names, and runs `fleet` if routines are 10% or more of usage. It runs an early sweep on demand if weekly usage crosses 75%.

Stowaway suggests. Your Chief of Staff approves advice, and you approve any change to a bot, a routine, or a skill.

## Command line tools

Run `python3 scripts/cli.py <command> --help`, or `stowaway <command> --help` after `pip install .`.

| Command | What it does |
|---|---|
| `triage` | Choose which bots to audit from a usage breakdown |
| `profile` | Price a team's transcripts and rank the fixes |
| `fleet` | Find routines that poll, repeat, or wake for nothing |
| `surface` | Weigh tool definitions and skill descriptions |
| `distill-logs` | Collapse a build or test log, and keep the evidence it recognises |
| `distill-manifest` | Slice a project at the right level of detail |
| `handoff` | Send only what changed, with proof |
| `lint-cache` | Find text that breaks prompt caching |
| `route` | Decide: delegate, ship, evict, or budget |
| `benchmark` | Run the reproducible benchmarks (`--check`, or `--check --estimate-only`) |

More examples:

```bash
# Routines that poll, repeat each other, or wake for nothing
python3 scripts/cli.py fleet routines.json --transcripts transcripts/

# Tool definitions that cost more than they are used
python3 scripts/cli.py surface tools.json --transcripts transcripts/

# One system in a big game, plus every system that touches its components
python3 scripts/cli.py distill-manifest MyGame --focus Assets/Scripts/HealthSystem.cs --budget 4000

# Send a teammate only what changed
python3 scripts/cli.py handoff send state.json --channel builder-qa

# What keeps breaking your prompt cache
python3 scripts/cli.py lint-cache SKILL.md routines/*.md

# Should I spawn a worker for this?
python3 scripts/cli.py route delegate --hub-context 60000 --calls-after 20 --work-calls 12 --raw-output 40000
```

## Benchmarks (synthetic)

<!-- benchmarks -->
| Workload | Before | After | Change | What was checked |
|---|---:|---:|---:|---|
| Failed game build log | 114,591 tokens | 1,296 | -98.9% | 44 of 44 planted errors kept, with file and line |
| ECS code around one system | 9,365 tokens | 3,984 | -57.5% | 18 of 18 reader and writer links kept |
| 12 refactor handoffs | 34,360 tokens | 3,798 | -88.9% | 12 of 12 states rebuilt exactly |
| Game session, 26 calls, raw habits | $2.01 | $0.14 | -93.3% | replayed at list prices |
| Same session, already grepping and minifying | $0.45 | $0.14 | -70.0% | the fairer comparison |
| Team of 7 bots, 154 calls, pasted logs | $1.63 | $0.36 | -78.0% | replayed, fixes re-priced in turn |
| Same team, logs already trimmed | $0.71 | $0.35 | -50.9% | the fairer comparison |
| 72 tool definitions, per session | $0.1614 | $0.0451 | -72.1% | priced on 200 sessions the choice had not seen |
| Routine prompt shared between runs | 1.3% | 97.1% | | measured on 24 consecutive renderings |
<!-- /benchmarks -->

This table is counted with `tiktoken` (`o200k_base`). To reproduce it, run `pip install tiktoken`, then `python3 scripts/cli.py benchmark --check`. Without `tiktoken` that command fails and says why. Add `--estimate-only` to check the built-in estimator's results instead. [Full results](benchmarks/RESULTS.md).

<p align="center">
  <img src="docs/assets/benchmark-savings.png" alt="Horizontal bar chart of four synthetic workloads, before and after Stowaway, counted with tiktoken/o200k_base. Failed game build log: 114,591 to 1,296 tokens, 98.9% smaller. ECS code around one system: 9,365 to 3,984 tokens, 57.5% smaller. 12 refactor handoffs: 34,360 to 3,798 tokens, 88.9% smaller. Game session of 26 calls, input tokens re-read: 3,530,642 to 235,251, 93.3% smaller." width="100%">
</p>

Read these numbers with care:

- The workloads are synthetic, generated from fixed seeds, and written by the same people as the tools.
- Dollars are a replay at grok-4.7 list prices. They are not a bill. Grok Bot plans draw on a weekly usage pool, so expect a direction, not a refund.
- No language model ran, so task success was not measured. Yang et al. (2026) and Satish et al. (2026) both show that shorter context can change what an agent does next.
- "Raw habits" means pasting whole logs. If your team already runs `grep`, look at the fairer rows.
- The tool row compares with keeping every definition pinned. Against a platform that already loads every tool on demand, the choice saved 23%.

We also ran the tools on [public data we did not write](benchmarks/REAL_WORLD.md): 16 system logs, and 133 Godot projects. The digest passed its own audit on 15 logs and refused one.

<p align="center">
  <img src="docs/assets/loghub-compression.png" alt="Horizontal bar chart of 16 public Loghub logs of 2,000 lines each, showing how much smaller each digest is. 15 logs passed the audit, from BGL at 55.3% smaller to OpenStack at 99.3% smaller. HPC was refused and returned unchanged, 0.0% smaller." width="100%">
</p>

### Separate battle test

Five more synthetic workloads, which the benchmarks above do not use, have their own script and seed. The project wrote them too, so this is a separate test and not an outside one. The results are for `v0.1.4`, counted with `tiktoken` (`o200k_base`). To reproduce them, run `python3 benchmarks/run_battle.py --check`.

| Scenario | Before | After | Result |
|---|---:|---:|---|
| CI failure log, 4,500 lines | 95,673 tokens | 1,130 tokens | 98.82% smaller, 8 of 8 planted failures kept |
| 120-file project, slice around one file | 81,386 tokens | 3,650 tokens | 95.52% smaller, 6 of 6 coupled files named |
| 20 handoffs of a 40-key state | 21,249 tokens | 4,189 tokens | 80.29% smaller, 20 of 20 verified and rebuilt exactly |
| 5 cache-busting prompts | 0% cacheable prefix | 98.33% to 98.90% of each file | 5 of 5 prompts fixed |
| 6-bot team replay | 621,270 input tokens re-read | 144,558 input tokens re-read | 76.73% smaller, 71.77% less at list prices |

<p align="center">
  <img src="docs/assets/battle-test-results.png" alt="Chart of the five separate synthetic battle-test scenarios on v0.1.4, counted with tiktoken/o200k_base. CI failure log: 95,673 to 1,130 tokens, 98.82% smaller. 120-file project slice: 81,386 to 3,650 tokens, 95.52% smaller. 20 handoffs: 21,249 to 4,189 tokens, 80.29% smaller. Five cache-busting prompts: cacheable prefix from 0% to 98.33-98.90% of each file, 5 of 5 fixed. Six-bot team replay: 621,270 to 144,558 input tokens re-read, 76.73% smaller." width="100%">
</p>

The first run, on `v0.1.2`, found that `lint-cache` missed some live queue counts and that `surface` recommended deferring tools it had just seen in use. Both are fixed. `lint-cache --write` moves a count only when it stands on its own line, never out of a table or a wrapped sentence. `surface` keeps every tool that was used in every session, tested from 1 to 20 sessions, and still defers the 71 tools that were never called. These are synthetic workloads, and the dollars are a replay at list prices, not billed usage. [Full battle test](benchmarks/BATTLE_TEST.md).

## How it oversees a whole team

Stowaway does not sit between your bots. It works in three layers:

1. **See.** Stowaway checks usage by bot, picks at most three to read, and traces each cost to the bot where it began. In Grok Bot it uses the tools the bot already has, so nobody exports anything.
2. **Decide.** Your Chief of Staff approves advice. You approve any change to a bot, a routine, or a skill.
3. **Do.** Every other bot carries a charter under 80 tokens and uses the shared skill before it moves something large.

It also works as a checkpoint: it reviews major work before it starts and after it finishes, and sweeps what each bot is working on once a week. See [What to say to Stowaway](#what-to-say-to-stowaway) for the phrases and the cadence.

The next audit checks whether each fix worked. [Team instructions](bot/TEAM_INSTRUCTIONS.md) has the exact text to paste for all three.

## What is different

**The sender pays.** A per-session profiler blames the bot that read a log. Stowaway blames the bot that pasted it. In the benchmark team, the builder bot goes from 18.0% of the cost to 64.6%, which changes who you talk to.

**Every digest is audited.** Two separately written detectors look for trouble in a log. The second one rereads the raw log and checks that each line it recognises as a failure or warning has an entry in the printed digest with its long words. Locations, counts, and codes are checked too. If anything is missing you get the raw log back. It can only check what it recognises: a failure worded in a way neither detector knows is folded with the routine lines.

**It says no.** Removing old context can cost more than carrying it. Delegating a small job usually does. `route` works out the break-even instead of assuming that smaller is cheaper.

**It knows how games break.** In an entity component system, two files can be coupled through a component with no import between them. Stowaway extracts who writes and who reads each component and prints that first. It reads Godot scenes, Unity YAML, and code for Unity DOTS, Bevy, and bitECS.

**Savings are re-priced, never added up.** Each fix edits the transcripts and the whole bill is run again. A fix that costs money is dropped.

## What we borrowed vs. what is novel

Stowaway combines published research with parts of its own. The ingredients are not ours, and we say whose they are.

**Borrowed:** the finding that shorter context can cost more under a prompt cache (Yang et al. 2026), cache-aware removal (Jia et al. 2026), pricing idle gaps (Khailo 2026), the cost of tool definitions (Pan et al. 2026, Chen and Shi 2026), the case for one agent by default (Chen et al. 2026), the ordering rule (Smith 1956), the wake interval (Harris 1913), hash trees (Merkle 1987), and log templates (Drain, 2017).

**Added by us**, and new to our knowledge in the sources we reviewed up to 27 December 2026:

- **Fares charged to the origin.** A token's whole trip, across every bot that carried it, goes on the bill of the bot that sent it.
- **Compression that can refuse.** Every digest is checked against its source, and withdrawn if evidence the audit recognises is missing.
- **State deltas with conflict detection.** Teammates send changed paths. The receiver is told `verified` only when its hash equals the sender's. A skipped update stops with exit code 3. Merging separate edits is a choice, and a merge is never called verified.
- **One break-even for every choice.** Paste or point, delegate or stay, keep or remove, pin or defer, all from the same price model.
- **A native overseer.** Triage, evidence, origin, approval, and follow-up, run by one bot beside a Chief of Staff.

[ARCHITECTURE.md](ARCHITECTURE.md) has the full comparison, the maths, the diagrams, 74 arXiv papers, and the tools that did parts of this first.

## With pstack

pstack makes one agent disciplined. Stowaway prices the traffic between agents. They share no commands and work well together. See [PSTACK_COMPANION.md](PSTACK_COMPANION.md).

## Set up the Grok Bot

Stowaway works beside your Chief of Staff. It proposes. The Chief of Staff approves the advice. You approve any change to a bot, a routine, or a skill.

1. Put this repository on your bots' shared computer, for example in `/workspace/stowaway`. The tagged release is the one to use:
   ```bash
   git clone --branch v0.1.4 --depth 1 https://github.com/NickAIDeveloper/stowaway /workspace/stowaway
   cd /workspace/stowaway && python3 -m unittest discover -s tests
   ```
2. Create a bot named Stowaway, with the title Token Economist, and give it block 1 of [bot/TEAM_INSTRUCTIONS.md](bot/TEAM_INSTRUCTIONS.md).
3. Add [SKILL.md](SKILL.md) as a private skill, and replace `<this repo>` with the path from step 1. All your bots can then use it.
4. Give your Chief of Staff block 2 of [bot/TEAM_INSTRUCTIONS.md](bot/TEAM_INSTRUCTIONS.md), and give the other bots block 3.
5. Say "run the audit". Add the weekly routine only after you like what the first report finds.

[bot/BOT_BLUEPRINT.md](bot/BOT_BLUEPRINT.md) covers each step, including what to expect when you try it. [bot/getting-started.md](bot/getting-started.md) is the first conversation after the bot is added. [bot/MARKETPLACE.md](bot/MARKETPLACE.md) covers sharing the bot.

## Limits

- You control the text you write, not how a platform assembles its prompt. Cache advice applies to your share of it.
- Transcripts have to be readable. In Grok Bot, Stowaway can read your own bots. They carry no system prompt or tool definitions, so its bill is lower than the real one. Elsewhere, bots export their own.
- Reading transcripts costs usage. That is why it checks usage first.
- Project parsing uses patterns, not a compiler. It can miss a reference built at run time. Go is outlined but its imports are not followed, and code in a language it cannot read is named in a warning.
- The digest recognises failures by their wording and by common log formats, mostly in English. It prints bare numbers as a list or a range, and does not audit them. It says how many other lines it left out. For a rare fault, open the raw log.
- The digest refuses anything that does not look like the output of a run. A log with no times, levels, or results is refused too.
- Token counts use a built-in estimator unless `tiktoken` is installed. [How far off it is](benchmarks/CALIBRATION.md).

## Documentation

| Document | What it covers |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | The design, the maths, the diagrams, and the research comparison |
| [docs/make_charts.py](docs/make_charts.py) | Redraws the three README charts from the recorded benchmark files |
| [benchmarks/RESULTS.md](benchmarks/RESULTS.md) | The full synthetic benchmark results |
| [benchmarks/REAL_WORLD.md](benchmarks/REAL_WORLD.md) | The same tools on public logs and projects |
| [benchmarks/BATTLE_TEST.md](benchmarks/BATTLE_TEST.md) | A separate synthetic battle test, the script that reproduces it, and the gaps it found |
| [PSTACK_COMPANION.md](PSTACK_COMPANION.md) | How Stowaway sits beside pstack |
| [bot/BOT_BLUEPRINT.md](bot/BOT_BLUEPRINT.md) | Creating the Grok Bot |
| [bot/TEAM_INSTRUCTIONS.md](bot/TEAM_INSTRUCTIONS.md) | The text for Stowaway, the Chief of Staff, and the other bots |
| [SKILL.md](SKILL.md) | The shared skill |
| [SECURITY.md](SECURITY.md) | How to report a vulnerability |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each release |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to propose a change |

Not related to [ph4ntonn/Stowaway](https://github.com/ph4ntonn/Stowaway), a network proxy for penetration testers.

MIT licensed. See [LICENSE](LICENSE).
