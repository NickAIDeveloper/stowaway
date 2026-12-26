"""Token counting with an exact path and an honest approximate path.

Every other module spends or saves "tokens", so this is the one place that says
what a token is. There are two counters:

* ``o200k_base`` through the optional ``tiktoken`` package. Exact for models that
  use that vocabulary and a proxy for every other model.
* ``estimate``, a deterministic, dependency-free approximation. It exists so the
  toolkit runs on a bare Python install and gives the same answer everywhere.

Why not the usual ``len(text) / 4``? Because that rule was tuned on English prose
and agent context is mostly logs, paths, GUIDs, and scene files, where a token is
closer to two characters. A flat ratio would under-count exactly the material we
want to catch. ``benchmarks/calibrate_tokens.py`` measures the error per kind of
text and writes it to ``benchmarks/CALIBRATION.md``.

Neither counter is the billing tokenizer of a hosted model. Treat ratios as
portable and absolute counts as close, and use billed usage when you have it.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Final, Literal
from collections.abc import Callable

CounterName = Literal["auto", "estimate", "tiktoken"]

# Byte-pair vocabularies split text along these seams before merging, so counting
# per seam follows the real tokenizer's structure instead of its average.
_SEAMS: Final = re.compile(
    r"(?P<hex>(?<![A-Za-z0-9])(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}(?![A-Za-z0-9]))"
    r"|(?P<word>[A-Z]+(?![a-z])|[A-Z]?[a-z]+)"
    r"|(?P<digits>[0-9]+)"
    r"|(?P<newline>[ \t]*[\r\n]+[ \t]*)"
    r"|(?P<space>[ \t]+)"
    r"|(?P<punct>[!-/:-@\[-`{-~]+)"
    r"|(?P<other>[^\x00-\x7f]+)"
    r"|(?P<control>.)",
    re.DOTALL,
)

# A lowercase word up to this long is usually a single vocabulary entry.
_COMMON_WORD: Final = 8


def _word_cost(word: str) -> float:
    if word.isupper() and len(word) > 2:
        # Capitals are rarer in training text, so they merge less.
        return max(1.0, len(word) / 3.2)
    if len(word) <= _COMMON_WORD:
        return 1.0
    return 1.0 + (len(word) - _COMMON_WORD) / 5.0


def estimate_tokens(text: str) -> int:
    """Return a deterministic approximation of the o200k_base token count."""
    total = 0.0
    for match in _SEAMS.finditer(text):
        kind, piece = match.lastgroup, match.group()
        if kind == "word":
            total += _word_cost(piece)
        elif kind == "digits":
            total += math.ceil(len(piece) / 3)  # o200k groups digits in threes
        elif kind == "hex":
            total += len(piece) / 1.75  # near-random text barely merges
        elif kind == "newline":
            total += 0.7  # often fuses with the punctuation before it
        elif kind == "space":
            total += 0.0 if len(piece) == 1 else 1.0  # one space rides on the next word
        elif kind == "punct":
            total += max(1.0, len(piece) / 2.2) if len(set(piece)) > 1 else max(1.0, len(piece) / 8)
        elif kind == "other":
            total += len(piece) * 0.75
        else:
            total += 1.0
    return math.ceil(total)


@lru_cache(maxsize=1)
def _tiktoken_counter() -> Callable[[str], int] | None:
    """Load tiktoken once. Any failure, including no network, means unavailable."""
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("o200k_base")
    except Exception:  # noqa: BLE001 - optional dependency; its failures vary by version
        return None
    # disallowed_special=() counts text such as "<|endoftext|>" instead of raising.
    return lambda text: len(encoding.encode(text, disallowed_special=()))


class TokenCounter:
    """A named counting function, so every report can say how it counted."""

    def __init__(self, name: CounterName = "auto") -> None:
        exact = _tiktoken_counter() if name in ("auto", "tiktoken") else None
        if name == "tiktoken" and exact is None:
            raise RuntimeError("tiktoken is not usable here; install it or pass --counter estimate")
        self.name: str = "tiktoken/o200k_base" if exact else "estimate"
        # Profiling counts the same prompt on many turns. The cache keeps that linear.
        self._count = lru_cache(maxsize=8192)(exact or estimate_tokens)

    def __call__(self, text: str) -> int:
        return self._count(text) if text else 0
