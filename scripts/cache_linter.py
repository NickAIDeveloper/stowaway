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
      changes no other line, in its content or its order. Only a line that stands on its own
      moves. A table row, or part of a sentence that wraps, is reported and left where it is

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

_S: Final = r"[ \t]{0,8}"
_E: Final = r"[*_`]{0,3}"  # Markdown emphasis
_J: Final = r"[ \t_-]{1,3}"  # between the words of a label: "queue depth", "queue_depth"
_THINGS: Final = r"(?:jobs?|items?|tasks?|messages?|requests?|entries|builds?|threads?|tickets?|reviews?|alerts?)"
_WAITING: Final = r"(?:waiting|queued|pending|running|active|outstanding|unprocessed)"
_COUNT_LABEL: Final = (
    rf"(?:(?:current|live){_J})?(?:"
    rf"(?:(?:jobs?|tasks?|messages?|work|builds?|requests?|review|email|deploy){_J})?(?:queue|backlog)(?:{_J}(?:depth|size|length|counts?))?"
    rf"|{_THINGS}{_J}(?:in|on){_J}(?:the{_J})?(?:queue|backlog)"
    rf"|{_THINGS}{_J}{_WAITING}|{_WAITING}{_J}{_THINGS}|(?:job|item|task){_J}counts?)"
)
_COUNT_VALUE: Final = (
    rf"{_E}\$?\d[\d,.]{{0,20}}{_E}"
    rf"(?:{_S}{_THINGS})?(?:{_S}(?:{_WAITING}|left|remaining|in{_S}(?:the{_S})?(?:queue|backlog)))?{_E}[.]?"
)
_COUNT: Final = rf"{_E}{_COUNT_LABEL}{_E}{_S}(?:[:=#]|is\b|are\b|now\b){_E}{_S}{_COUNT_VALUE}"
_COUNT_SENTENCE: Final = (
    rf"{_E}(?:There{_S}(?:is|are){_S}(?:currently{_S}|now{_S})?)?{_E}\d[\d,]{{0,20}}{_E}{_S}{_THINGS}{_S}"
    rf"(?:(?:is|are){_S})?(?:currently{_S}|now{_S}|still{_S})?"
    rf"(?:(?:in|on){_S}(?:the{_S})?(?:queue|backlog)|{_WAITING}(?:{_S}in{_S}(?:the{_S})?queue)?){_E}[.]?"
)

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
            r"(?<!max )(?<!maximum )(?<!limit )\b(?:unread|pending|open|queued|remaining|used|so far|attempt|iteration|turn|step|usage|balance|spent)\b(?![^\n]{0,20}\b(?:limit|max\w*|budget|cap)\b)[^\n.]{0,24}?[:=#][*_\s]{0,6}\$?\d[\d,.]*%?",
            re.I,
        ),
        0.9,
        "a running count moves between calls",
    ),
    Rule(
        "counter",
        # Live queue and backlog counts: "Queue depth: 14 items waiting", "**Jobs in queue:** 3",
        # "queue_depth: 14", "14 jobs queued". The count has to be the whole line or the whole table
        # cell. "Queue size: 50 per worker" and "Task queue: 3 retries, then give up" are settings.
        # Anchored, and every repeat is bounded, so a hostile line stays linear.
        re.compile(
            rf"^{_S}(?:(?:[-*+>]|\d{{1,3}}[.)]){_S})?(?:\([^()\n]{{1,80}}\){_S})?(?:{_COUNT}|{_COUNT_SENTENCE}){_S}\r?$"
            rf"|\|{_S}(?:{_COUNT}|{_E}{_COUNT_LABEL}{_E}{_S}\|{_S}{_COUNT_VALUE}){_S}(?=\|)",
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
    stays: str = ""  # why the rewrite leaves it in place, if it does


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
_FENCE: Final = re.compile(r"\s*(`{3,}|~{3,})")


def _change(line: str) -> tuple[float, list[tuple[Rule, str]]]:
    hits = [(rule, match.group()) for rule in RULES if (match := rule.pattern.search(line))]
    # Hits on one line usually move together (a date and its clock), so take the largest
    # rather than treating them as independent.
    return max((rule.change for rule, _ in hits), default=0.0), hits


_TABLE_ROW: Final = re.compile(r"\s*\|.*\|\s*$")
_BLOCK_START: Final = re.compile(r"\s*(?:[-*+>]\s|\d{1,3}[.)]\s|#{1,6}\s|```|~~~|\|)")
_LABEL_LINE: Final = re.compile(r"\s*(?:[-*+>]\s+)?[*_]{0,3}\w[\w -]{0,40}[*_]{0,3}[:=]")
_SNAKE_LABEL: Final = re.compile(r"\s*[*`]{0,3}[a-z0-9]+(?:_[a-z0-9]+)+[*`]{0,3}\s*[:=]")
_SENTENCE_END: Final = re.compile(r"[.!?:;][*_)\"']{0,4}\s*$")
_DANGLING: Final = re.compile(
    r"(?:[,(]|\b(?:a|an|the|if|when|while|whenever|once|until|unless|is|are|was|were|has|have|of|and|or|to|than|then"
    r"|with|for|in|on|at|by|that|exceeds?|reaches|above|below|over|under|from|as|because|where|about|only))\s*$",
    re.IGNORECASE,
)


def _wraps(before: str, after: str, *, live: bool) -> bool:
    """Does a sentence run from one line onto the next? live says the first line holds a live value.

    When in doubt the answer is yes. A value left at the top costs tokens, but a line taken out of a
    sentence changes an instruction.
    """
    if not before.strip() or not after.strip() or before.lstrip().startswith(("#", "|")) or _BLOCK_START.match(after):
        return False
    if _SENTENCE_END.search(before):
        return False
    if _DANGLING.search(before):
        return True
    first = after.lstrip()[0]
    if not (first.islower() or first.isdigit()):
        return False
    if first.islower() and not _LABEL_LINE.match(after):
        return True
    # "queue depth: 100" and "14 jobs queued" may stand alone or sit in a sentence. The line above decides.
    return not (live or _LABEL_LINE.match(before) or _SNAKE_LABEL.match(after))


def _stays(lines: list[str], index: int, pinned: set[int]) -> str:
    """Why a volatile line may not be moved, or nothing if it may."""
    if index in pinned:
        return "front matter or code"
    line = lines[index]
    if _TABLE_ROW.match(line):
        return "a table row"
    before = lines[index - 1] if index else ""
    after = lines[index + 1] if index + 1 < len(lines) else ""
    if _wraps(before, line, live=_change(before)[0] > 0) or _wraps(line, after, live=True):
        return "part of a sentence"
    return ""


def _live_start(lines: list[str]) -> int:
    """Where the final live section begins, or the number of lines if there is none.

    A heading of the same rank after it means that instructions follow, so it is not the final part.
    """
    start, fence = len(lines), ""
    for index, line in enumerate(lines):
        mark = _FENCE.match(line)
        if fence:
            fence = "" if mark and mark[1].startswith(fence) else fence
        elif mark:
            fence = mark[1]
        elif line.strip() == LIVE_HEADING:
            start = index
        elif re.match(r"#{1,2}\s", line):
            start = len(lines)
    return start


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
    pinned.update(range(_live_start(lines), len(lines)))
    fence = ""
    for index, line in enumerate(lines):
        mark = _FENCE.match(line)
        if mark and not fence:
            fence = mark[1]
            pinned.add(index)
        elif fence:
            pinned.add(index)
            if mark and mark[1].startswith(fence):
                fence = ""
    return pinned


def repartition(text: str) -> str:
    """Move volatile lines to the end, each labelled with the section it came from.

    Lines in code fences, front matter, tables and wrapped sentences stay, because moving them would
    change what they mean; they are still reported. Running this twice changes nothing.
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
        elif _change(line)[0] > 0 and not _stays(lines, index, pinned):
            moved.append((section, line))
        else:
            keep.append(line)
    if not moved:
        return text
    # Within the live section the same rule applies: what changes least goes first.
    order = boarding_order(Block(str(i), 1 + len(line), _change(line)[0]) for i, (_, line) in enumerate(moved))
    body = "\n".join(keep).rstrip("\n")
    if _live_start(keep) == len(keep):
        body += f"\n\n{LIVE_HEADING}\n"
    rows = [f"- ({moved[int(b.name)][0]}) {moved[int(b.name)][1].strip().removeprefix('- ')}" for b in order]
    return body + "\n" + "\n".join(rows) + "\n"


def _blocks(text: str, count: TokenCounter) -> list[Block]:
    return [Block(str(n), count(line + "\n"), _change(line)[0]) for n, line in enumerate(text.split("\n"), 1)]


def lint(text: str, count: TokenCounter) -> LintReport:
    blocks, lines = _blocks(text, count), text.split("\n")
    findings = []
    behind = sum(block.tokens for block in blocks)
    pinned, live = _pinned(lines), _live_start(lines)
    for index, (block, line) in enumerate(zip(blocks, lines, strict=True)):
        # A live value in the final live section is where it should be.
        for rule, matched in _change(line)[1] if index < live else ():
            stays = _stays(lines, index, pinned)
            findings.append(Finding(index + 1, rule.name, matched.strip()[:80], rule.change, rule.why, behind, stays))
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
