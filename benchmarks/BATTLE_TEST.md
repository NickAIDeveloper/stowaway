# Separate synthetic battle test

This is a second set of synthetic workloads, kept apart from the main benchmarks. The project wrote it, so it is not an outside check. It has its own script, seed, and generators, and imports nothing from `benchmarks/fixtures.py`. It was first run on 27 December 2026 against a fresh clone of `v0.1.2`, where it found two behaviour gaps. `v0.1.3` fixed both for the cases tested here. A later review found where those fixes stopped short, and `v0.1.4` completes them. This page reports `v0.1.4`.

To reproduce every number on this page:

```bash
pip install tiktoken
python3 benchmarks/run_battle.py --check
```

All counts are `tiktoken` (`o200k_base`). Dollars are a replay at grok-4.7 list prices, not billed usage, and no language model ran, so task success was not measured.

## Results on v0.1.4

<!-- battle-test -->
| Scenario | Before | After | Smaller | What was checked |
|---|---:|---:|---:|---|
| 1. CI failure log, 4,500 lines, `distill-logs` | 95,673 tokens | 1,130 tokens | 98.82% | 8 of 8 planted failures kept verbatim, audit passed |
| 2. 120-file project, `distill-manifest --focus` | 81,386 tokens | 3,650 tokens | 95.52% | 6 of 6 coupled files named, under the 4,000-token budget |
| 3. 20 handoffs of a 40-key state, `handoff` | 21,249 tokens | 4,189 tokens | 80.29% | 20 of 20 received as verified and rebuilt exactly |
| 4. 5 cache-busting prompts, `lint-cache --write` | 0% cacheable prefix on all 5 | 98.33% to 98.90% of each file cacheable | | 5 of 5 prompts fixed and pass `--check`, permissions, CRLF and BOM kept |
| 5. 6-bot team replay, `profile` | 621,270 input tokens re-read | 144,558 input tokens re-read | 76.73% | list-price replay cost $0.4973 to $0.1404, 71.77% less |
<!-- /battle-test -->

<p align="center">
  <img src="../docs/assets/battle-test-results.png" alt="Chart of the five separate synthetic battle-test scenarios on v0.1.4, counted with tiktoken/o200k_base. CI failure log: 95,673 to 1,130 tokens, 98.82% smaller. 120-file project slice: 81,386 to 3,650 tokens, 95.52% smaller. 20 handoffs: 21,249 to 4,189 tokens, 80.29% smaller. Five cache-busting prompts: cacheable prefix from 0% to 98.33-98.90% of each file, 5 of 5 fixed. Six-bot team replay: 621,270 to 144,558 input tokens re-read, 76.73% smaller." width="100%">
</p>

The chart is drawn by [docs/make_charts.py](../docs/make_charts.py) from the table above.

## The five workloads

1. **A heavy CI failure log.** 4,500 lines of mixed npm, Docker, Cargo, TypeScript and pytest output, with 8 failures planted in it, including the trap line `ERROR 4 tests failed, 0 warnings`. `distill-logs` cut it from 95,673 to 1,130 tokens and kept all 8 failures word for word. Its own audit passed.
2. **A 120-file project.** TypeScript services, Python workers, Godot scenes and shaders, and shared JSON config. Six files import or call `src/billing/LedgerService.ts`. Asked for that file with a 4,000-token budget, `distill-manifest` returned 3,650 tokens instead of the 81,386 tokens of the whole project, and named all 6 coupled files. Three of them came with an outline, and three by path and line count only.
3. **Twenty handoffs between four bots.** One sprint state of 40 keys was passed 20 times among four bots, first as a keyframe and then as deltas. Pasting the full state every time costs 21,249 tokens. The Stowaway envelopes cost 4,189 tokens. All 20 receives printed `verified`, and all 20 rebuilt the sender's state exactly. In a separate test the receiver skipped an update, and the next receive exited `3`, changed nothing, and did not print `verified`.
4. **Five cache-busting prompts.** Each routine or system prompt began with a timestamp, a `{{run_id}}` line, and a live count line. A prefix cache stops at the first change, so the cacheable prefix was 0 tokens on all 5. After `lint-cache --write`, all 5 prompts had 98.33% to 98.90% of the file as a stable prefix, all 5 passed `lint-cache --check`, and file permissions, CRLF line endings and the byte-order mark were kept.
5. **A six-bot team, 18 routines and 85 tools.** Seven days of synthetic usage, six bot transcripts with pasted CI logs, repeated file reads and one shared relay, 18 routines, and a catalogue of 85 tools of which 14 were called. `triage` put the top 3 bots first, which together were 74% of usage. `profile` replayed the transcripts and priced every fix: input tokens re-read fell from 621,270 to 144,558, and the list-price replay cost from $0.4973 to $0.1404. `fleet` found all 3 polling routines, which wake 672 times a week each, and the pair of routines that start at the same minute.

## The two gaps, and how they were closed

**Live queue counts at the top of a prompt.** On `v0.1.2`, `lint-cache` knew count words such as `open`, `pending` and `queued`, but not `Queue depth: 14 items waiting` or `Jobs in queue: 3`. Those lines stayed at the top after `--write`, so only 3 of the 5 prompts were fixed. `v0.1.3` added a rule for queue and backlog counts. That rule also matched inside sentences and table rows, so `--write` could take the middle line out of a wrapped instruction, and it missed forms such as `**Queue depth:** 14` and `14 jobs queued`. On `v0.1.4` the count has to be the whole line. A table row, or part of a sentence that wraps, is reported and left in place. Settings such as `Queue size: 50 per worker` and `Max queue depth: 100` are left alone.

**Tool deferral from few sessions.** On `v0.1.2`, `surface` compared a smoothed estimate of each tool's use with its break-even. After one session, a tool that had been called scored about 67%. The break-even for the 14 called tools was 74% to 99%, so all 14 were recommended for loading on demand. `v0.1.3` kept called tools pinned below 3 sessions, and from the third session the same error came back: 8 of the 14 were deferred at 3 sessions and 3 of them still at 20, although every session used every tool. On `v0.1.4`, a tool that was called is deferred only when the sessions rule out, with 95% confidence, that it is used often enough to stay. A tool used in every session is never deferred. A tool called in 1 of 10 sessions still can be.

The one session of this workload, repeated under new session names:

| Sessions, 14 tools used in each | Called tools kept loaded | Uncalled tools loaded on demand |
|---:|---:|---:|
| 1 | 14 of 14 | 71 of 71 |
| 2 | 14 of 14 | 71 of 71 |
| 3 | 14 of 14 | 71 of 71 |
| 4 | 14 of 14 | 71 of 71 |
| 5 | 14 of 14 | 71 of 71 |
| 6 | 14 of 14 | 71 of 71 |
| 8 | 14 of 14 | 71 of 71 |
| 10 | 14 of 14 | 71 of 71 |
| 20 | 14 of 14 | 71 of 71 |

| Check | v0.1.2 | v0.1.3 | v0.1.4 |
|---|---|---|---|
| Prompts whose cacheable prefix was recovered | 3 of 5 | 5 of 5 | 5 of 5 |
| Called tools kept loaded, 1 session | 0 of 14 | 14 of 14 | 14 of 14 |
| Called tools kept loaded, 3 sessions | not measured | 6 of 14 | 14 of 14 |
| Called tools kept loaded, 20 sessions | not measured | 11 of 14 | 14 of 14 |

For a tool first used late in a session, the price model alone can favour deferral even at 100% use, by about 5% on this workload. `surface` keeps such a tool pinned anyway, because deferring it would add a lookup to every session.
