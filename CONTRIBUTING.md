# Contributing

```bash
python3 -m unittest discover -s tests -v
python3 scripts/cli.py benchmark --check
ruff check . && ruff format --check . && mypy
```

The tests need only Python 3.10+. With `tiktoken` installed, the benchmark check covers exact counts too.

## What a change needs

- **A compressor needs an audit.** If it cannot show what it kept, it must return its input.
- **A saving needs a re-pricing.** Add fixes to `WASTE` in `waste_profiler.py` so the replay measures them after the others.
- **A number needs a command.** Do not type a result into the docs. Run `benchmark --write`, which fills in the README table.
- **A citation needs a link you opened.** Check the title, authors, and date at the source.
- **No runtime dependencies.** The tools run on computers the user did not set up.

A useful bug report has the smallest log, scene, or transcript that goes wrong. Remove private data first.

Good places to start: diagnostic formats we misread, engines we do not parse, and cache rules that flag stable text.
