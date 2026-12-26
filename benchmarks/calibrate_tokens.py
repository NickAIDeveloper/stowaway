"""Measure the dependency-free estimator against tiktoken's o200k_base.

    python3 benchmarks/calibrate_tokens.py NAME=GLOB [NAME=GLOB ...]

Each NAME is a kind of text. The files are yours to choose: CALIBRATION.md lists the
public corpora used for the published table. Requires tiktoken.
"""

from __future__ import annotations

import argparse
import glob
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from tokens import TokenCounter, estimate_tokens  # noqa: E402

CHUNK = 4000  # characters; about the size of one tool result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("corpora", nargs="+", metavar="NAME=GLOB")
    parser.add_argument("--max-chunks", type=int, default=400)
    args = parser.parse_args()
    exact = TokenCounter("tiktoken")
    print("| Kind of text | Chunks | Exact tokens | Estimator bias | Median error per chunk | chars/4 bias |")
    print("|---|---:|---:|---:|---:|---:|")
    for corpus in args.corpora:
        name, _, pattern = corpus.partition("=")
        chunks: list[str] = []
        for path in sorted(glob.glob(pattern, recursive=True)):
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            chunks += [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)]
        chunks = [c for c in chunks if len(c) > 200]
        chunks = chunks[:: max(1, len(chunks) // args.max_chunks)]
        if not chunks:
            print(f"no text matched {pattern}", file=sys.stderr)
            return 1
        truth = [exact(c) for c in chunks]
        guess = [estimate_tokens(c) for c in chunks]
        errors = [abs(g - t) / t for g, t in zip(guess, truth, strict=True)]
        flat = sum(len(c) / 4 for c in chunks)
        print(
            f"| {name} | {len(chunks)} | {sum(truth):,} | {sum(guess) / sum(truth) - 1:+.1%} "
            f"| {statistics.median(errors):.1%} | {flat / sum(truth) - 1:+.1%} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
