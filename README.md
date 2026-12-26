# Stowaway

**Find the tokens riding free in your agent team, and put them off.**

An agent re-sends its context on every call. A 9,000-token log pasted once and carried for 40 calls is billed like 96,750 fresh tokens at the prices used here, even with a perfect cache. Paste it to three teammates and you pay three more times. Those are stowaways.

Stowaway is a skill, a command line tool, and a Grok Bot that works beside your Chief of Staff. It prices each token's whole trip, charges it to the bot that put it on board, and hands you a smaller replacement, with a stated check of what it kept.

Python 3.10+, standard library only. No proxy, no telemetry, no model calls.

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
| 72 tool definitions, per session | $0.1614 | $0.0464 | -71.3% | priced on 200 sessions the choice had not seen |
| Routine prompt shared between runs | 1.3% | 97.1% | | measured on 24 consecutive renderings |
<!-- /benchmarks -->

This table is counted with `tiktoken` (`o200k_base`). To reproduce it, run `pip install tiktoken`, then `python3 scripts/cli.py benchmark --check`. Without `tiktoken` that command fails and says why. Add `--estimate-only` to check the built-in estimator's results instead. [Full results](benchmarks/RESULTS.md).

Read these numbers with care:

- The workloads are synthetic, generated from fixed seeds, and written by the same people as the tools.
- Dollars are a replay at grok-4.7 list prices. They are not a bill. Grok Bot plans draw on a weekly usage pool, so expect a direction, not a refund.
- No language model ran, so task success was not measured. Yang et al. (2026) and Satish et al. (2026) both show that shorter context can change what an agent does next.
- "Raw habits" means pasting whole logs. If your team already runs `grep`, look at the fairer rows.
- The tool row compares with keeping every definition pinned. Against a platform that already loads every tool on demand, the choice saved 21%.

We also ran the tools on [public data we did not write](benchmarks/REAL_WORLD.md): 16 system logs, and 133 Godot projects. The digest passed its own audit on 15 logs and refused one.

## Try it

```bash
git clone https://github.com/NickAIDeveloper/stowaway && cd stowaway

# Optional: pip install . adds a "stowaway" command that does the same as python3 scripts/cli.py

# Paste in your usage breakdown: which bots are worth reading?
python3 scripts/cli.py triage usage.txt

# What each of them put on board, and what to change
python3 scripts/cli.py profile transcripts/ --save this-week.json

# Routines that poll, repeat each other, or wake for nothing
python3 scripts/cli.py fleet routines.json --transcripts transcripts/

# Tool definitions that cost more than they are used
python3 scripts/cli.py surface tools.json --transcripts transcripts/

# A failed build, reduced to its evidence
python3 scripts/cli.py distill-logs build.log

# One system in a big game, plus every system that touches its components
python3 scripts/cli.py distill-manifest MyGame --focus Assets/Scripts/HealthSystem.cs --budget 4000

# Send a teammate only what changed
python3 scripts/cli.py handoff send state.json --channel builder-qa

# What keeps breaking your prompt cache
python3 scripts/cli.py lint-cache SKILL.md routines/*.md

# Should I spawn a worker for this?
python3 scripts/cli.py route delegate --hub-context 60000 --calls-after 20 --work-calls 12 --raw-output 40000
```

## How it oversees a whole team

Stowaway does not sit between your bots. It works in three layers:

1. **See.** Stowaway checks usage by bot, picks at most three to read, and traces each cost to the bot where it began. In Grok Bot it uses the tools the bot already has, so nobody exports anything.
2. **Decide.** Your Chief of Staff approves advice. You approve any change to a bot, a routine, or a skill.
3. **Do.** Every other bot carries a charter under 80 tokens and uses the shared skill before it moves something large.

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

1. Put this repo on your bots' shared computer, for example in `/workspace/stowaway`.
2. Create a bot named Stowaway and give it block 1 of [bot/TEAM_INSTRUCTIONS.md](bot/TEAM_INSTRUCTIONS.md).
3. Add [SKILL.md](SKILL.md) as a private skill. All your bots can then use it.
4. Give your Chief of Staff block 2, and the other bots block 3.
5. Say "run the audit". Add the weekly routine once you like what it finds.

[bot/BOT_BLUEPRINT.md](bot/BOT_BLUEPRINT.md) covers each step. [bot/MARKETPLACE.md](bot/MARKETPLACE.md) covers sharing the bot.

## Limits

- You control the text you write, not how a platform assembles its prompt. Cache advice applies to your share of it.
- Transcripts have to be readable. In Grok Bot, Stowaway can read your own bots. They carry no system prompt or tool definitions, so its bill is lower than the real one. Elsewhere, bots export their own.
- Reading transcripts costs usage. That is why it checks usage first.
- Project parsing uses patterns, not a compiler. It can miss a reference built at run time.
- The digest recognises failures by their wording and by common log formats, mostly in English. It prints bare numbers as a list or a range, and does not audit them. For a rare fault, open the raw log.
- The digest refuses anything that does not look like the output of a run. A log with no times, levels, or results is refused too.
- Token counts use a built-in estimator unless `tiktoken` is installed. [How far off it is](benchmarks/CALIBRATION.md).

Not related to [ph4ntonn/Stowaway](https://github.com/ph4ntonn/Stowaway), a network proxy for penetration testers.

MIT licensed. [Contributing](CONTRIBUTING.md).
