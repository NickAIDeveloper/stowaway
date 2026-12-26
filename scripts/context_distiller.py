"""Collapse a noisy log to its evidence, and return the raw log if any recognised evidence is lost.

A failed game build can print thousands of lines to say eleven things. This module looks
for the eleven, keeps every place each one happened, and counts the rest.

Method
    1. Mask the variable parts of each line to get a template, as the Drain log parser does
       (He et al. 2017), and group lines by template.
    2. Attach stack frames and source excerpts to the error above them. Keep the first stack
       in full and count the distinct others.
    3. Print each error once with its exact count and every file:line where it occurred.
    4. Audit the result. A second, separate pass collects the evidence in the raw log and
       checks it against the *printed* digest. If anything is missing, return the raw log.

Step 4 is the point. Sokolov (2026) found that at equal savings the evidence kept by
different compressors ranged from none to all of it, and that no method kept more than about
two thirds of facts spread through prose. So this module refuses prose, treats the raw log as
the default, and makes the digest earn its place.

Two detectors look for trouble. severity() here sorts lines into errors and warnings. alarm() in
alarms.py is written separately and is broader. A line that only alarm() objects to is printed as
a "check". The audit uses alarm() on its own to confirm that every line it objects to has a
printed entry holding all of that line's long words, so it catches a slip in the patterns
or the grouping here for any line that alarm() knows.

What the audit covers, for each line that either detector recognises: file:line locations, words
of four or more letters, diagnostic codes, quoted names on error lines, and exact counts. A failed
result such as "BUILD FAILED" is printed once, at its last line, without a count.

What it does not cover: a failure worded in a way neither detector knows; bare numbers, which are
printed as a list or a range; other informational lines, which are counted by template; and the
frames of repeated or very long stacks. Long random identifiers are masked. The receipt gives the
raw log's path and hash for all of these.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Final, Literal
from collections.abc import Iterable

from alarms import alarm
from tokens import TokenCounter

Severity = Literal["error", "warning", "check"]

# --- reading lines --------------------------------------------------------------------

_ANSI: Final = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CLOCK: Final = re.compile(
    r"^\s*\[?(?:\d{4}[-/]\d\d[-/]\d\d[T ])?\d\d:\d\d:\d\d(?:[.,:]\d+)?(?:Z|[+-]\d\d:?\d\d)?\]?\s*"
)

_NAME: Final = r"[\w@+~-]+\.[A-Za-z][A-Za-z0-9]{0,11}"
_FILE: Final = (
    # Unity allows "Assets/My Scripts/Foo.cs". Accept spaces only in a folder name, only at the
    # start of a line, so that "unused variable x at src/a.cpp:12" keeps its message.
    # A leading level word belongs to the message: "ERROR src/a.ts:12".
    rf"^\s*(?!(?:ERROR|ERR|FATAL|FAIL|FAILED|WARN|WARNING|INFO|DEBUG|TRACE) )"
    rf"(?:[A-Za-z]:[\\/])?(?:[\w.@+~-]+[\\/]|[\w@+~-]+(?: [\w@+~-]+)+[\\/])+(?:[\w.@+~-]+\.)?{_NAME}"
    # The lookbehind starts each search at the front of a path, not once per letter of it.
    rf"|(?<![\w.@+~/\\-])(?:[A-Za-z]:[\\/]|[a-z]{{1,12}}://)?[\w.@+~/\\-]*?{_NAME}"
)
# path(12,34)  path(12)  path:12:34  path:12  and Python's File "path", line 12
_LOCATION: Final = re.compile(
    rf'File "(?P<py>[^"]+)", line (?P<pyline>\d+)'
    rf"|(?P<file>{_FILE})(?:\((?P<p1>\d+)(?:,\d+)*\)|:(?P<p2>\d+)(?::\d+)?)(?![\w.])"
)
_ERROR: Final = re.compile(
    r"\b(?:errors?|fatal|fail(?:ed|ures?|s)?|panic(?:ked)?|exception|\w+(?:Error|Exception)|segfault"
    r"|segmentation fault|bus error|core dumped|stack overflow|out of memory|OOMKilled|CrashLoopBackOff|DeadlineExceeded"
    r"|(?:Err)?ImagePull(?:BackOff)?|E(?:TIMEDOUT|CONN(?:RESET|REFUSED|ABORTED))|connection (?:reset|refused|timed out)"
    r"|(?:request|gateway|connection) time-?out(?=\s*$|\s+(?!\d|is\b|of\b|set\b)\w)|50\d (?:bad gateway|service unavailable|gateway time-?out|internal server error)|SIG(?:SEGV|ABRT|BUS|ILL|FPE|KILL)"
    r"|undefined (?:reference|symbols?)|unresolved external|multiple definition|ld returned|critical(?=\s?[:\]])"
    r"|(?-i:CRITICAL|CRIT|EMERG|ALERT|ERR))\b"
    r"|\bERR!|^E\s{2,}|\bTraceback \(most recent call last\)|\bld(?:\.\w{1,8})?: (?!warning)|\*\*\* \[|^not ok\b"
    r"|\bexit(?:ed)?(?: with)?(?: code| status| value)?[ :=]{1,3}(?:-?0*[1-9]|0x0*[1-9a-f])"
    r"|(?-i:^[EF]\d{4} \d\d:\d\d:\d\d|^[EF]/[\w.-]{1,80}\s*\(|^\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+\d+\s+\d+ [EF] )",
    re.IGNORECASE,
)
_WARNING: Final = re.compile(
    r"\b(?:warnings?|warn)\b"
    r"|(?-i:^W\d{4} \d\d:\d\d:\d\d|^W/[\w.-]{1,80}\s*\(|^\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+\d+\s+\d+ W )",
    re.IGNORECASE,
)
# "0 errors" and "errors: 0" mention errors without being one. These words are taken out of a line
# before it is judged, so they can never excuse an error that shares the line. "worker 0 failed" and
# "connect failed: 0 bytes read" are failures and stay.
_ZERO_COUNT: Final = re.compile(
    r"(?<![\w.,])(?:0|no|zero|without) (?:(?:fatal|critical) )?"
    r"(?:(?:errors|warnings|failures|exceptions)\b|(?:error|warning|failure)\(s\))"
    r"|\b(?:no|zero|without) (?:error|warning|failure)\b"
    r"|(?:^|[,;(|] ?|\b(?:with|and|passed|had|found) )0 (?:error|warning|failure|failed)\b"
    r"|\b(?:errors|warnings|failures|exceptions|(?:error|warning|failure)\(s\)) ?[:=] ?0(?!\w|\.\d)"
    r"|\b(?:error|warning|failure|failed) ?= ?0(?!\w|\.\d)"
    r"|\b(?:failed|failure): ?0(?= ?(?:$|[,;|)\]]))",
    re.IGNORECASE,
)
_FILE_NAME: Final = re.compile(r"[\w-]{0,80}\.[A-Za-z][A-Za-z0-9]{0,6}(?!\w)|[-/\\][\w.-]")  # error-page.tsx
_CODE: Final = re.compile(r"\b(?:error|warning)\s*\[?((?:[A-Z]{1,6}\d{2,6}))\b", re.IGNORECASE)
_FRAME: Final = re.compile(
    r"^\s+at\b|^\s*-->|^\s*\d*\s*\||^\s+File \"|^\s*\^+[\s~^]*$|^\s*#\d+\s|^\s*~+|^Caused by:|^\s+\.\.\. \d+ more"
)
_OUTCOME: Final = re.compile(
    r"\b(?:build|compil\w+|tests?|suites?|export|import|link\w*|bake\w*|pipeline)\b.*"
    r"\b(?:succeeded|failed|passed|complete[d]?|finished|aborted)\b"
    r"|\bexit(?:ed)?(?: with)?(?: code| status)?[ :=]+\d+|\bFound \d+ errors?\b|\bBUILD (?:SUCCESSFUL|FAILED)\b"
    r"|\b\d+ (?:passed|failed)\b",
    re.IGNORECASE,
)
_NAMED_ERROR: Final = re.compile(
    r"\b(?i:error|warning|fatal|critical|panic|segmentation fault|core dumped)\b|\b[A-Z]\w*(?:Error|Exception)\b"
)
_VARIABLE: Final = re.compile(
    r"'[^'\n]{1,200}'|\"[^\"\n]{1,200}\"|`[^`\n]{1,200}`"  # quoted names
    r"|\b0x[0-9a-fA-F]+\b"
    r"|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"
    r"|\b(?=[0-9a-f]*\d)[0-9a-f]{16,64}\b"
    r"|(?<![\w.])-?\d+(?:\.\d+)*(?=(?:ms|s|m|h|%|[KMGT]i?B|fps|x)?(?![\w]))"
)
_LONG_LINE: Final = 2000  # characters
_QUOTES: Final = ("'", '"', "`")
_PATHLIKE: Final = re.compile(r"(?:[\w@.+-]+[/\\]){1,}[\w@.+-]+|\b[\w@+-]+\.[a-z][a-z0-9]{1,8}\b")


def _last_draw(line: str) -> str:
    """A carriage return redraws a line, so only the last draw counts, unless an earlier one was trouble."""
    *earlier, last = line.rstrip("\r").split("\r")
    return " ".join([*dict.fromkeys(draw.strip() for draw in earlier if alarm(draw)), last]).rstrip()


def clean_lines(text: str) -> list[str]:
    """Undo terminal effects."""
    lines = _ANSI.sub("", text).replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [_last_draw(line) for line in lines]


def _said(line: str) -> str:
    """The message, without its clock and without counts of nothing."""
    return _ZERO_COUNT.sub(" ", _CLOCK.sub("", line))


def is_outcome(line: str) -> bool:
    """A summary such as "Build failed with 7 errors" reports problems. It is not another one."""
    return len(line) < 300 and bool(_OUTCOME.search(_CLOCK.sub("", line))) and not _NAMED_ERROR.search(_said(line))


def severity(line: str) -> Severity | None:
    """Error, warning, or neither, by pattern."""
    if is_outcome(line):
        return None
    body = _said(line)
    problem = next((match for match in _ERROR.finditer(body) if not _FILE_NAME.match(body, match.end())), None)
    caution = _WARNING.search(body)
    if caution and (not problem or caution.start() < problem.start()):
        return "warning"  # the leading word is the level: "warning: error callback unused"
    return "error" if problem else None


def level_of(line: str) -> Severity | None:
    """What to print a line as. A line the patterns pass but the word list doubts is a "check"."""
    return severity(line) or ("check" if alarm(line) and not is_outcome(line) else None)


def locations(line: str) -> list[tuple[str, int]]:
    """Every file:line on a line. A clock such as 12:30:45 has no extension, so never matches."""
    found = []
    for match in _LOCATION.finditer(_CLOCK.sub("", line)):
        path = (match["py"] or match["file"]).strip()
        found.append((path, int(match["pyline"] or match["p1"] or match["p2"])))
    return found


_LISTING: Final = re.compile(r"^\s*\d+(?:\||\t|→)")  # how agents' file readers number source lines
_STAMP: Final = re.compile(r"^.{0,40}?\d\d:\d\d:\d\d")  # looser than _CLOCK: syslog dates and hostnames come first
_LEVEL_FIRST: Final = re.compile(r"^\s*\[?(?:trace|debug|info|notice|warn(?:ing)?|error|fatal)\b", re.IGNORECASE)
_LEVEL_FIELD: Final = re.compile(r"^.{0,120}?\b(?:TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|FATAL)\b")
_STEP: Final = re.compile(r"^\s*(?:\[\w+\] ?)?[\[(]?\s*\d+\s*(?:/|of)\s*\d+[\])]?\s")


def _quiet_shape(body: str) -> str:
    """The shape of a line that is not a problem.

    Digits inside a word stay (ticket T12, node R02-M1). Masking them too would digest more logs,
    and would also make a table of unique records look like repetition.
    """
    return _PATHLIKE.sub("<path>", _VARIABLE.sub("#", body))


def is_log(lines: list[str]) -> bool:
    """Is this the output of a run, or a document, listing, or source file?

    Folding repeated lines is right for a log and wrong for a page someone asked to read. When in
    doubt the answer is no, because a log left alone costs tokens and a page folded loses facts.
    """
    body = [line for line in lines if line.strip()]
    if not body or sum(bool(_LISTING.match(line)) for line in body) > len(body) / 2:
        return False

    def from_a_run(line: str) -> bool:
        return bool(
            _STAMP.match(line)
            or _LEVEL_FIRST.match(line)
            or _LEVEL_FIELD.match(line)
            or _STEP.match(line)
            or is_outcome(line)
            or (severity(line) and locations(line))
            or _TRACEBACK in line
        )

    signs = sum(map(from_a_run, body))
    if signs >= max(3, len(body) / 10):
        return True
    # A long import log may hold a thousand near-identical lines and one result.
    return signs > 0 and len(body) >= 100 and len({_quiet_shape(line) for line in body}) < len(body) / 2


# --- grouping ------------------------------------------------------------------------------


@dataclass(slots=True)
class Variant:
    """One concrete filling of a template, such as one missing type name."""

    names: tuple[str, ...]
    count: int = 0
    places: OrderedDict[str, list[int]] = field(default_factory=OrderedDict)


@dataclass(slots=True)
class Problem:
    severity: Severity
    template: str
    first_line: int
    headline: str
    count: int = 0
    numbers: list[tuple[str, ...]] = field(default_factory=list)
    variants: OrderedDict[tuple[str, ...], Variant] = field(default_factory=OrderedDict)
    stacks: OrderedDict[tuple[str, ...], int] = field(default_factory=OrderedDict)


def _template(line: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Split a diagnostic into its shape, its quoted names, and its bare numbers."""
    body = _LOCATION.sub("<at>", _CLOCK.sub("", line)).strip()
    names: list[str] = []
    numbers: list[str] = []

    def mask(match: re.Match[str]) -> str:
        value = match.group()
        if value.startswith(_QUOTES):
            names.append(value[1:-1])
            return value[0] + "*" + value[0]
        numbers.append(value)
        return "#"

    codes = _CODE.findall(body)
    shape = _VARIABLE.sub(mask, body)
    # The code is inside the shape already (CS0246 is one word, so nothing masks it), but two
    # codes must never share a group even if a future mask is greedier.
    return shape + "".join(f"\0{code}" for code in codes), tuple(names), tuple(numbers)


def _group(lines: list[str]) -> tuple[list[Problem], list[tuple[int, str]]]:
    """Fold lines into problems, and return the lines that belong to none."""
    problems: OrderedDict[tuple[str, str], Problem] = OrderedDict()
    rest: list[tuple[int, str]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        level = level_of(line)
        if level is None:
            rest.append((index + 1, line))
            index += 1
            continue
        start, frames, headline = index, [], line
        index += 1
        if _TRACEBACK in line:
            # Python prints the message last, after the stack.
            while index < len(lines) and (lines[index].startswith((" ", "\t")) or not lines[index]):
                frames.append(lines[index])
                index += 1
            if index < len(lines):
                headline = lines[index]
                index += 1
        else:
            while index < len(lines) and _FRAME.search(lines[index]) and level_of(lines[index]) is None:
                frames.append(lines[index])
                index += 1

        shape, names, numbers = _template(headline)
        problem = problems.setdefault((level, shape), Problem(level, shape.split("\0")[0], start + 1, headline))
        problem.count += 1
        if numbers:
            problem.numbers.append(numbers)
        variant = problem.variants.setdefault(names, Variant(names))
        variant.count += 1
        # Godot, Rust, and Python put the location under the message, so fall back to the
        # nearest frame. Python's nearest frame is the last one.
        where = locations(headline)
        if not where:
            order = reversed(frames) if "Traceback" in line else iter(frames)
            where = next((found for frame in order if (found := locations(frame))), [])
        for path, number in where:
            variant.places.setdefault(path, []).append(number)
        stack = tuple(frame.strip() for frame in frames if frame.strip())
        if stack:
            problem.stacks[stack] = problem.stacks.get(stack, 0) + 1
    return list(problems.values()), rest


# --- printing ----------------------------------------------------------------------------


def _runs(numbers: Iterable[int]) -> str:
    """12,40,40 prints as 12,40x2: repeats matter, because they are part of the count."""
    return ",".join(f"{n}x{c}" if c > 1 else str(n) for n, c in sorted(Counter(numbers).items()))


def _places(places: OrderedDict[str, list[int]]) -> str:
    # Angle brackets keep a path with spaces readable by both a model and the audit below.
    return " ".join(f"{f'<{p}>' if ' ' in p else p}:{_runs(numbers)}" for p, numbers in places.items())


def _number_note(problem: Problem) -> str:
    """Show bare numbers when they never vary, else their range, position by position."""
    if not problem.numbers or len({len(n) for n in problem.numbers}) != 1:
        return ""
    notes = []
    for column in zip(*problem.numbers, strict=True):
        distinct = list(OrderedDict.fromkeys(column))
        if len(distinct) <= 4:
            notes.append("|".join(distinct))
        else:
            try:
                ordered = sorted(distinct, key=float)
            except ValueError:
                ordered = distinct
            notes.append(f"{ordered[0]}..{ordered[-1]}")
    return f"  (# = {', '.join(notes)})"


def _footprint(problem: Problem) -> object:
    """What was hit and where, ignoring how it was worded."""
    return [(v.names, v.count, list(v.places.items())) for v in problem.variants.values()], list(problem.stacks)


def _print_problem(problem: Problem, twin: Problem | None = None) -> list[str]:
    # Said once, a line needs no template. Printing it whole keeps its numbers in place.
    once = _CLOCK.sub("", problem.headline).strip() if problem.count == 1 else ""
    said = once or f"{problem.template}{_number_note(problem)}"
    out = [f"{problem.severity} x{problem.count} first@L{problem.first_line}: {said}"]
    if twin is not None:
        # One shader fault is reported again for every graphics API, with the same places.
        return [*out, f"  same names and places as first@L{twin.first_line}"]
    for variant in problem.variants.values():
        if once and all((path, n) in locations(once) for path, numbers in variant.places.items() for n in numbers):
            continue
        label = " ".join(repr(name) if " " in name else name for name in variant.names)
        times = f" x{variant.count}" if len(problem.variants) > 1 and variant.count > 1 else ""
        where = _places(variant.places)
        if label or where:
            out.append("  " + " ".join(part for part in (label + times, where and "@ " + where) if part))
    if problem.stacks:
        first = next(iter(problem.stacks))
        out += [f"    {frame}" for frame in first[:12]]
        if len(first) > 12:
            out.append(f"    ... {len(first) - 12} more frames in the raw log")
        if len(problem.stacks) > 1:
            out.append(f"    ({len(problem.stacks) - 1} other distinct stacks in the raw log)")
    return out


_PLACE_READER: Final = re.compile(r"(?:<([^>\n]+)>|(\S+?)):(\d+(?:x\d+)?(?:,\d+(?:x\d+)?)*)(?=\s|$)")


def read_places(digest_text: str) -> set[tuple[str, int]]:
    """Read locations back out of a printed digest. The audit trusts this, not the objects."""
    found = set(locations(digest_text))
    for bracketed, bare, runs in _PLACE_READER.findall(digest_text):
        found |= {(bracketed or bare, int(run.split("x")[0])) for run in runs.split(",")}
    return found


_TRACEBACK: Final = "Traceback (most recent call last)"
_ENTRY: Final = re.compile(r"(?:error|warning|check) x(\d+) first@L(\d+): ")
_TWIN: Final = re.compile(r"  same names and places as first@L(\d+)$")


# Random identifiers are masked in a digest. The letters inside one are not words anybody wrote.
_IDENTIFIER: Final = re.compile(
    r"\b(?:0x[0-9a-fA-F]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|(?=[a-f]*\d)[0-9a-f]{16,64})\b"
)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d]{4,}", text))


def _together(groups: list[set[int]]) -> bool:
    """Is some entry in every group? Starting from the smallest keeps a long log cheap."""
    first, *others = sorted(groups, key=len)
    return any(all(entry in group for group in others) for entry in first)


def unprinted(raw_lines: list[str], digest_text: str) -> list[str]:
    """Lines that alarm() objects to and the printed digest does not account for.

    This asks alarms.py, never severity() or the groups, and reads only the printed text. Each
    line needs one entry that holds all its long words, and the entries must count at least as
    many problems as there are such lines.
    """
    entries: list[set[str]] = []
    at_line: dict[str, set[str]] = {}
    outcomes: set[str] = set()
    shown = 0
    current: set[str] | None = None
    for line in digest_text.split("\n"):
        if match := _ENTRY.match(line):
            current = at_line[match[2]] = _words(line[match.end() :])
            entries.append(current)
            shown += int(match[1])
        elif current is not None and line.startswith("  "):
            twin = _TWIN.match(line)
            current |= at_line.get(twin[1], set()) if twin else _words(line)
        else:
            current = None
            if line.startswith("outcome L"):
                outcomes.add(line.partition(": ")[2])
    holders: dict[str, set[int]] = {}
    for number, words in enumerate(entries):
        for word in words:
            holders.setdefault(word, set()).add(number)

    needed: dict[frozenset[str], str] = {}
    expected, in_stack = 0, False
    for line in raw_lines:
        if _TRACEBACK in line:
            in_stack = True  # the message after the stack speaks for the whole traceback
            continue
        if in_stack and (not line or line.startswith((" ", "\t"))):
            continue
        body = _CLOCK.sub("", line)
        if not in_stack and (not alarm(line) or body.strip() in outcomes):
            continue
        in_stack = False
        expected += 1
        needed.setdefault(
            frozenset(_words(_LOCATION.sub(lambda m: f" {m['py'] or m['file']} ", _IDENTIFIER.sub(" ", body)))),
            body.strip(),
        )
    missing = [
        line
        for words, line in needed.items()
        if words and not _together([holders.get(word, set()) for word in words])
    ]
    if shown < expected:
        missing.append(f"{expected} suspicious lines, digest accounts for {shown}")
    return missing


def audit(raw_lines: list[str], digest_text: str) -> list[str]:
    """List the evidence in the raw log that a reader of the digest could not find."""
    missing = unprinted(raw_lines, digest_text)
    printed = read_places(digest_text)
    # Most names are a word of their own, with or without quotes, so ask this before searching the text.
    words = {word.strip("'\"`:,.()") for word in digest_text.split()}
    counts: Counter[str] = Counter()
    in_stack = False
    for line in raw_lines:
        if _TRACEBACK in line:
            # One Python problem spans this header, a stack, and a final message. Count the
            # header here and check the message for facts without counting it again.
            counts["error"] += 1
            in_stack = True
            continue
        if in_stack and (not line or line.startswith((" ", "\t"))):
            continue
        level = "error" if in_stack else level_of(line)
        if level is None:
            continue
        counts[level] += not in_stack
        in_stack = False
        missing += [f"{path}:{n}" for path, n in locations(line) if (path, n) not in printed]
        missing += [code for code in _CODE.findall(line) if code not in digest_text]
        if level == "error":
            body = _LOCATION.sub("", _CLOCK.sub("", line))
            missing += [
                v[1:-1] for v in _VARIABLE.findall(body) if v.startswith(_QUOTES) and v[1:-1] not in words and v[1:-1] not in digest_text
            ]
    for name, expected in counts.items():
        shown = sum(int(n) for n in re.findall(rf"^{name} x(\d+) ", digest_text, re.MULTILINE))
        if shown != expected:
            missing.append(f"{name} count {expected}, digest shows {shown}")
    return missing


@dataclass(frozen=True, slots=True)
class Distilled:
    text: str
    raw_tokens: int
    tokens: int
    changed: bool
    reason: str

    @property
    def reduction(self) -> float:
        return 1 - self.tokens / self.raw_tokens if self.raw_tokens else 0.0


def distill_log(text: str, count: TokenCounter, *, source: str = "stdin", quiet_templates: int = 8) -> Distilled:
    """Digest a log, or return it untouched with the reason."""
    raw_tokens = count(text)

    def unchanged(reason: str) -> Distilled:
        return Distilled(text, raw_tokens, raw_tokens, False, reason)

    lines = clean_lines(text)
    if len(lines) < 8:
        return unchanged("too short to be worth a digest")
    for number, line in enumerate(lines, 1):
        if len(line) > _LONG_LINE:
            # Minified code and encoded blobs. Keep them away from the patterns, which are written
            # for lines a person could read.
            if alarm(line):
                return unchanged(f"line {number} reports trouble and is too long to digest safely")
            lines[number - 1] = line[:_LONG_LINE]
    if not is_log(lines):
        return unchanged("does not look like the output of a run; folding it could lose facts")
    problems, rest = _group(lines)

    quiet: Counter[str] = Counter()
    example: dict[str, tuple[int, str]] = {}
    outcomes: OrderedDict[str, int] = OrderedDict()
    for number, line in rest:
        if not line.strip():
            continue
        body = _CLOCK.sub("", line).strip()
        if is_outcome(line):
            outcomes[body] = number  # the last time wins: a retry's outcome is the one that stands
            continue
        shape = _quiet_shape(body)
        quiet[shape] += 1
        example.setdefault(shape, (number, body))

    # A run whose lines are all different has nothing to fold.
    said = sum(1 for line in lines if line.strip())
    repeated = sum(n for n in quiet.values() if n > 1) + sum(p.count for p in problems) + len(outcomes)
    if said == 0 or repeated / said < 0.3:
        return unchanged("reads as prose or unique records; digesting it would lose facts")

    sha = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    out = [f"[log digest] {len(lines)} lines, sha256 {sha[:16]}, raw: {source}"]
    # Old good news can go. A failure is never dropped to save space.
    good = [body for body in outcomes if not alarm(body)]
    dropped = set(good[:-12])
    if dropped:
        out.append(f"outcomes: {len(dropped)} earlier ones without a failure are not shown")
    out += [f"outcome L{number}: {body}" for body, number in outcomes.items() if body not in dropped]
    for level in ("error", "warning", "check"):
        printed: dict[str, Problem] = {}  # the first problem with each footprint
        for problem in problems:
            if problem.severity == level:
                footprint = repr(_footprint(problem))
                twin = printed.get(footprint)
                out += _print_problem(problem, twin)
                if twin is None and any(variant.places for variant in problem.variants.values()):
                    printed[footprint] = problem
    shown = [(shape, times) for shape, times in quiet.most_common(quiet_templates) if times > 1]
    for shape, times in shown:
        number, body = example[shape]
        out.append(f"info x{times} e.g. L{number}: {body[:160]}")
    # A line said once among thousands is often the anomaly, so show the rare end as well.
    common = {shape for shape, _ in shown}
    rare = [shape for shape, times in quiet.items() if times == 1 and shape not in common][:quiet_templates]
    out += [f"once L{example[shape][0]}: {example[shape][1][:160]}" for shape in rare]
    shown_shapes = common | set(rare)
    if hidden := [times for shape, times in quiet.items() if shape not in shown_shapes]:
        out.append(f"info: {sum(hidden)} more lines in {len(hidden)} other shapes, not shown")

    digest_text = "\n".join(out) + "\n"
    missing = audit(lines, digest_text)
    if missing:
        return unchanged(f"audit failed, {len(missing)} facts missing, first: {missing[0]}")
    tokens = count(digest_text)
    if tokens >= raw_tokens:
        return unchanged("the digest would be larger")
    # The audit vouches for lines that report trouble in words it knows, and for nothing else.
    reason = "audit passed for recognised failures"
    if hidden:
        reason += f"; {sum(hidden):,} other lines in {len(hidden)} shapes not shown"
    return Distilled(digest_text, raw_tokens, tokens, True, reason)
