# Changelog

All notable changes to Stowaway are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [0.1.3] - 2026-12-27

Two fixes found by an independent battle test on five new synthetic workloads.

### Fixed

- `lint-cache` now finds live queue and backlog counts such as `Queue depth: 14 items waiting` and `Jobs in queue: 3`, and `--write` moves them to the end. Before, those lines stayed at the top and broke the prompt cache. The new rule is linear in the length of a line, and ordinary prose such as `Use 3 steps` is left alone.
- `surface` no longer recommends loading on demand a tool that was called, when fewer than 3 sessions were observed. With one session it used to recommend deferring every tool, including the ones that were called. It now keeps those tools pinned and says the estimates are tentative. With 3 or more sessions the price decides as before.

### Added

- [benchmarks/BATTLE_TEST.md](benchmarks/BATTLE_TEST.md), the independent battle test and its results on 0.1.3.
- A third chart, [docs/assets/battle-test-results.png](docs/assets/battle-test-results.png), drawn by [docs/make_charts.py](docs/make_charts.py), and an "Independent battle test" subsection in the README.
- Regression tests for both fixes.

### Changed

- [bot/getting-started.md](bot/getting-started.md) clones the tagged release `v0.1.3`.

## [0.1.2] - 2026-12-27

Presentation and guidance release. The tools and the published benchmark numbers are unchanged from 0.1.1.

### Added

- A hero banner at the top of the README.
- Two charts drawn from the recorded results by [docs/make_charts.py](docs/make_charts.py): the synthetic token benchmarks, and the 16 public Loghub logs, including the one log the digest refused.
- A "What to say to Stowaway" section in the README, with phrases for the bot and for any teammate using the skill, and the checkpoint cadence: pre-flight and post-flight reviews on major jobs, and a weekly sweep of what each bot is working on.
- Pre-work and post-work checkpoints in the Chief of Staff instructions, and three on-demand phrases in the bot profile: "review this before we start", "review what we just finished", and "check active team waste".
- A short list of suggested phrases that [bot/getting-started.md](bot/getting-started.md) shows new users once setup is done.

### Changed

- [bot/getting-started.md](bot/getting-started.md) clones the tagged release `v0.1.2`.

## [0.1.1] - 2026-12-27

Documentation and repository presentation for the public release. The tools, the tests, and the published benchmark numbers are unchanged from 0.1.0.

### Added

- Status, license, Python, dependency, and release badges on the README.
- A short quick start, a table of every command line tool, and a documentation index.
- [SECURITY.md](SECURITY.md), this changelog, issue templates, and a pull request template.

### Changed

- [bot/getting-started.md](bot/getting-started.md) clones the tagged release `v0.1.1`.

## [0.1.0] - 2026-12-27

First public release.

### Added

- Command line tools: `triage`, `profile`, `fleet`, `surface`, `distill-logs`, `distill-manifest`, `handoff`, `lint-cache`, `route`, and `benchmark`.
- A skill, bot instructions, and setup notes for a Grok Bot that works beside a Chief of Staff.
- Reproducible synthetic benchmarks, and a check on public logs and Godot projects.
- Fixes from the first quality and security reviews, including an independent digest audit and a handoff that does not report `verified` when the receiver does not match the sender.
