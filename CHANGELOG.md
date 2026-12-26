# Changelog

All notable changes to Stowaway are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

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
