## What this changes

## Why

## Checks

- [ ] `python3 -m unittest discover -s tests` passes
- [ ] `python3 scripts/cli.py benchmark --check --estimate-only` passes
- [ ] If a published number changed, `python3 scripts/cli.py benchmark --check` was run with `tiktoken` installed, and the docs were updated by `benchmark --write`
- [ ] No private paths, names, or secrets were added
- [ ] A compressor still returns its input when it cannot show what it kept
