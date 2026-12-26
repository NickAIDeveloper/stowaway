"""Find the bytes that break a cached prompt, and move them where they do no harm.

A prefix cache matches from the first byte and stops at the first difference. One timestamp
at the top of a 6,000-token routine prompt means all 6,000 tokens are read uncached on every
run. Lumer et al. (2026) measured this across three providers and recommend keeping dynamic
content at the end of the system prompt. Dai and Liu (2026) found cache rewrites to be under
10% of prompt tokens yet more than half of input spend in one production workspace.

This linter
    * finds volatile text: clocks, counters, ids, template slots, temporary paths
    * estimates how often each one changes between calls
    * scores the prompt by expected cached tokens, using ``fare.expected_cached_tokens``
    * proposes a layout that moves volatile lines to a final "Live values" section and
      changes no other line, in its content or its order

Given two real versions of a prompt it skips the guessing and reports where they diverge.

Limit worth knowing: Grok Bot assembles the full prompt itself, and you control only the parts
you write, such as skills, routine instructions, and briefs. Stable text in those parts is
necessary for reuse. It is not sufficient, because the platform decides what surrounds it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from fare import Block, boarding_order, expected_cached_tokens
from tokens import TokenCounter


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    change: float  # probability that the value differs on the next call
    why: str


# A date in a sentence about the past is a fact. A date beside one of these words is a clock.
_LIVE: Final = r"(?:now|today|current(?:ly)?|as of|generated|updated|refreshed|last (?:run|sync|seen|checked)|timestamp|time is|date is|date:|time:)"
_DATE: Final = r"(?:\d{4}-\d\d-\d\d|\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2},? \d{4})"

RULES: Final = (
    Rule(
        "clock",
        re.compile(
            rf"\b{_LIVE}\b[^\n]{{0,40}}?\b\d{{1,2}}:\d\d(?::\d\d)?\b|\b\d{{4}}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?Z?\b",
            re.I,
        ),
        1.0,
        "a time of day differs on every call",
    ),
    Rule(
        "live date",
        re.compile(rf"\b{_LIVE}[^\n]{{0,30}}?{_DATE}", re.I),
        0.2,
        "today's date breaks the prefix at least once a day",
    ),
    Rule(
        "template slot",
        re.compile(
            # Find the closing braces first, and look no further than a slot could reach. Without both,
            # an unclosed "{{" before a long run of spaces takes minutes.
            r"\{\{(?=[\w.\-\s]{0,200}\}\})[\w.\-\s]*?(?:now|date|time|uuid|random|count|id|status)[\w.\-\s]*\}\}"
            r"|\$\((?:date|uuidgen)[^)]{0,200}\)",
            re.I,
        ),
        1.0,
        "this slot is filled with a new value on each call",
    ),
    Rule(
        "run id",
        re.compile(
            r"\b(?:run|session|request|trace|job|build|conversation)[ _-]?(?:id|number|no\.?)?\s*[:=#]\s*(?=[\w-]*\d)[\w-]{3,}",
            re.I,
        ),
        1.0,
        "an identifier for this run is new every run",
    ),
    Rule(
        "uuid",
        re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I),
        0.5,
        "a UUID is often generated per run; keep it if it names something permanent",
    ),
    Rule(
        "counter",
        re.compile(
            r"(?<!max )(?<!maximum )(?<!limit )\b(?:unread|pending|open|queued|remaining|used|so far|attempt|iteration|turn|step|usage|balance|spent)\b(?![^\n]{0,20}\b(?:limit|max\w*|budget|cap)\b)[^\n.]{0,24}?[:=#]\s*\$?\d[\d,.]*%?",
            re.I,
        ),
        0.9,
        "a running count moves between calls",
    ),
    Rule(
        "counter",
        re.compile(
            # Live queue and backlog counts: "Queue depth: 14 items waiting", "Jobs in queue: 3".
            # Every repeat is bounded and none is nested, so a hostile line stays linear.
            r"(?<!max )(?<!maximum )(?<!limit )"
            r"(?:\b(?:queue|backlog)(?:[ \t]+(?:depth|size|length|count))?"
            r"|\b(?:jobs?|items?|tasks?|messages?|requests?|entries|builds?)[ \t]+(?:in|on)[ \t]+(?:the[ \t]+)?(?:queue|backlog)"
            r"|\b(?:jobs?|items?|tasks?)[ \t]+(?:waiting|queued|pending)"
            r"|\b(?:job|item|task|backlog|queue)[ \t]+counts?)"
            r"[ \t]*[:=#][ \t]*\$?\d[\d,.]*",
            re.I,
        ),
        0.9,
        "a live queue or backlog count moves between calls",
    ),
    Rule(
        "temporary path",
        re.compile(r"/tmp/[\w./-]{0,200}\d[\w./-]*|/var/folders/[\w./-]+"),
        0.8,
        "temporary paths are created per run",
    ),
)


@dataclass(frozen=True, slots=True)
class Finding:
    line: int
    rule: str
    text: str
    change: float
    why: str
    tokens_behind: int  # tokens after this point that lose their cache when it changes


@dataclass(frozen=True, slots=True)
class LintReport:
    tokens: int
    findings: list[Finding]
    expected_cached: float
    expected_cached_after: float
    layout: str

    @property
    def stability(self) -> float:
        """Expected share of this text served from cache on the next call, 0 to 1."""
        return self.expected_cached / self.tokens if self.tokens else 1.0

    @property
    def stability_after(self) -> float:
        return self.expected_cached_after / self.tokens if self.tokens else 1.0


LIVE_HEADING: Final = "## Live values"


def _change(line: str) -> tuple[float, list[tuple[Rule, str]]]:
    hits = [(rule, match.group()) for rule in RULES if (match := rule.pattern.search(line))]
    # Hits on one line usually move together (a date and its clock), so take the largest
    # rather than treating them as independent.
    return max((rule.change for rule, _ in hits), default=0.0), hits


def _pinned(lines: list[str]) -> set[int]:
    """Lines that must stay put: front matter, fenced code, and an existing live section."""
    pinned: set[int] = set()
    if lines and lines[0].strip() == "---":
        for index, line in enumerate(lines):
            pinned.add(index)
            if index and line.strip() == "---":
                break
        else:
            pinned.clear()  # an unclosed rule is a divider, not front matter
    fence, live = "", False
    for index, line in enumerate(lines):
        live = live or line.strip() == LIVE_HEADING
        mark = re.match(r"\s*(```+|~~~+)", line)
        if mark and not fence:
            fence = mark[1]
            pinned.add(index)
        elif fence:
            pinned.add(index)
            if mark and mark[1].startswith(fence):
                fence = ""
        elif live:
            pinned.add(index)
    return pinned


def repartition(text: str) -> str:
    """Move volatile lines to the end, each labelled with the section it came from.

    Lines in code fences and front matter stay, because moving them would change what they
    mean; they are still reported. Running this twice changes nothing.
    """
    lines = text.split("\n")
    pinned = _pinned(lines)
    keep: list[str] = []
    moved: list[tuple[str, str]] = []
    section = "top"
    for index, line in enumerate(lines):
        if index not in pinned and (heading := re.match(r"#{1,6}\s+(.*)", line)):
            section = heading[1].strip()
            keep.append(line)
        elif index not in pinned and _change(line)[0] > 0:
            moved.append((section, line))
        else:
            keep.append(line)
    if not moved:
        return text
    # Within the live section the same rule applies: what changes least goes first.
    order = boarding_order(Block(str(i), 1 + len(line), _change(line)[0]) for i, (_, line) in enumerate(moved))
    body = "\n".join(keep).rstrip("\n")
    if LIVE_HEADING not in keep:
        body += f"\n\n{LIVE_HEADING}\n"
    rows = [f"- ({moved[int(b.name)][0]}) {moved[int(b.name)][1].strip().removeprefix('- ')}" for b in order]
    return body + "\n" + "\n".join(rows) + "\n"


def _blocks(text: str, count: TokenCounter) -> list[Block]:
    return [Block(str(n), count(line + "\n"), _change(line)[0]) for n, line in enumerate(text.split("\n"), 1)]


def lint(text: str, count: TokenCounter) -> LintReport:
    blocks = _blocks(text, count)
    findings = []
    behind = sum(block.tokens for block in blocks)
    for block, line in zip(blocks, text.split("\n"), strict=True):
        for rule, matched in _change(line)[1]:
            findings.append(Finding(int(block.name), rule.name, matched.strip()[:80], rule.change, rule.why, behind))
        behind -= block.tokens
    layout = repartition(text)
    total = sum(block.tokens for block in blocks)
    # The rewrite adds a heading and labels. Score both layouts against the original size, so
    # added text cannot pose as an improvement.
    after = min(float(total), expected_cached_tokens(_blocks(layout, count)))
    return LintReport(total, findings, expected_cached_tokens(blocks), after, layout)


def common_prefix(a: str, b: str) -> int:
    """Length in characters of the shared prefix."""
    limit = min(len(a), len(b))
    if a[:limit] == b[:limit]:
        return limit
    low, high = 0, limit  # a[:low] matches; a[:high] does not
    while high - low > 1:
        middle = (low + high) // 2
        if a[low:middle] == b[low:middle]:
            low = middle
        else:
            high = middle
    return low


@dataclass(frozen=True, slots=True)
class Divergence:
    line: int
    before: str
    after: str
    cached_tokens: int
    tokens: int


def compare(old: str, new: str, count: TokenCounter) -> Divergence | None:
    """Measure where two real versions of a prompt part ways. None means byte-identical."""
    if old == new:
        return None
    at = common_prefix(old, new)
    start = new.rfind("\n", 0, at) + 1

    def line_at(text: str) -> str:
        end = text.find("\n", at)
        return text[start : end if end >= 0 else len(text)][:160]

    return Divergence(new.count("\n", 0, at) + 1, line_at(old), line_at(new), count(new[:at]), count(new))
