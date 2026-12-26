"""Collapse a noisy log to its evidence, and prove none of it went missing.

A failed game build can print thousands of lines to say eleven things. This module finds the
eleven, keeps every place each one happened, and counts the rest.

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

What the audit covers: file:line locations on error and warning lines, every
word of four or more letters on those lines, diagnostic codes, quoted names on error lines,
and exact error and warning counts. What it does not cover:
informational lines, which are counted by template, and the frames of repeated stacks. The
receipt gives the raw log's path and hash for both.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Final, Literal
from collections.abc import Iterable

from tokens import TokenCounter

Severity = Literal["error", "warning"]

# --- reading lines --------------------------------------------------------------------

_ANSI: Final = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CLOCK: Final = re.compile(
    r"^\s*\[?(?:\d{4}[-/]\d\d[-/]\d\d[T ])?\d\d:\d\d:\d\d(?:[.,:]\d+)?(?:Z|[+-]\d\d:?\d\d)?\]?\s*"
)

_NAME: Final = r"[\w@+~-]+\.[A-Za-z][A-Za-z0-9]{0,11}"
_FILE: Final = (
    # Unity allows "Assets/My Scripts/Foo.cs". Accept spaces only in a folder name, only at the
    # start of a line, so that "unused variable x at src/a.cpp:12" keeps its message.
    rf"^\s*(?:[A-Za-z]:[\\/])?(?:[\w.@+~-]+[\\/]|[\w@+~-]+(?: [\w@+~-]+)+[\\/])+(?:[\w.@+~-]+\.)?{_NAME}"
    rf"|(?:[A-Za-z]:[\\/]|[a-z]+://)?[\w.@+~/\\-]*?{_NAME}"
)
# path(12,34)  path(12)  path:12:34  path:12  and Python's File "path", line 12
_LOCATION: Final = re.compile(
    rf'File "(?P<py>[^"]+)", line (?P<pyline>\d+)'
    rf"|(?P<file>{_FILE})(?:\((?P<p1>\d+)(?:,\d+)*\)|:(?P<p2>\d+)(?::\d+)?)(?![\w.])"
)
_ERROR: Final = re.compile(
    r"\b(?:fatal error|error|fatal|panic(?:ked)?|FAILED|FAIL|[A-Z]\w*(?:Error|Exception))\b"
    r"|^E\s{2,}|\bTraceback \(most recent call last\)",
    re.IGNORECASE,
)
_WARNING: Final = re.compile(r"\b(?:warning|warn)\b", re.IGNORECASE)
# "0 errors", "errors: 0", and "error-handler.ts" mention errors without being one.
_NOT_A_PROBLEM: Final = re.compile(
    r"\b(?:0|no) (?:errors?|warnings?|failed|failures?)\b|\b(?:errors?|warnings?|failed|failures?)\s*[:=]\s*0\b",
    re.IGNORECASE,
)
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
_NAMED_ERROR: Final = re.compile(r"\b(?:error|warning)\b|\b[A-Z]\w*(?:Error|Exception)\b")
_VARIABLE: Final = re.compile(
    r"'[^'\n]{1,200}'|\"[^\"\n]{1,200}\"|`[^`\n]{1,200}`"  # quoted names
    r"|\b0x[0-9a-fA-F]+\b"
    r"|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"
    r"|\b(?=[0-9a-f]*\d)[0-9a-f]{16,64}\b"
    r"|(?<![\w.])-?\d+(?:\.\d+)*(?=(?:ms|s|m|h|%|[KMGT]i?B|fps|x)?(?![\w]))"
)
_QUOTES: Final = ("'", '"', "`")
_PATHLIKE: Final = re.compile(r"(?:[\w@.+-]+[/\\]){1,}[\w@.+-]+|\b[\w@+-]+\.[a-z][a-z0-9]{1,8}\b")


def clean_lines(text: str) -> list[str]:
    """Undo terminal effects. A carriage return redraws a line, so only the last draw counts."""
    lines = _ANSI.sub("", text).replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.rstrip("\r").rsplit("\r", 1)[-1].rstrip() for line in lines]


def is_outcome(line: str) -> bool:
    """A summary such as "Build failed with 7 errors" reports problems. It is not another one."""
    body = _CLOCK.sub("", line)
    return bool(_OUTCOME.search(body)) and len(body) < 300 and not _NAMED_ERROR.search(body)


def severity(line: str) -> Severity | None:
    body = _CLOCK.sub("", line)
    if _NOT_A_PROBLEM.search(body) or is_outcome(line):
        return None
    problem, caution = _ERROR.search(body), _WARNING.search(body)
    if problem and body[problem.end() : problem.end() + 1] in tuple("-_/\\."):
        problem = None  # part of a file name such as error-page.tsx
    if caution and (not problem or caution.start() < problem.start()):
        return "warning"  # the leading word is the level: "warning: error callback unused"
    return "error" if problem else None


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
            or "Traceback (most recent call last)" in line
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
        level = severity(line)
        if level is None:
            rest.append((index + 1, line))
            index += 1
            continue
        start, frames, headline = index, [], line
        index += 1
        if "Traceback (most recent call last)" in line:
            # Python prints the message last, after the stack.
            while index < len(lines) and (lines[index].startswith((" ", "\t")) or not lines[index]):
                frames.append(lines[index])
                index += 1
            if index < len(lines):
                headline = lines[index]
                index += 1
        else:
            while index < len(lines) and _FRAME.search(lines[index]) and severity(lines[index]) is None:
                frames.append(lines[index])
                index += 1

        shape, names, numbers = _template(headline)
        problem = problems.setdefault((level, shape), Problem(level, shape.split("\0")[0], start + 1))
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
    out = [
        f"{problem.severity} x{problem.count} first@L{problem.first_line}: {problem.template}{_number_note(problem)}"
    ]
    if twin is not None:
        # One shader fault is reported again for every graphics API, with the same places.
        return [*out, f"  same names and places as first@L{twin.first_line}"]
    for variant in problem.variants.values():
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


def audit(raw_lines: list[str], digest_text: str) -> list[str]:
    """List the evidence in the raw log that a reader of the digest could not find."""
    missing: list[str] = []
    printed = read_places(digest_text)
    words = set(re.findall(r"[^\W\d]{4,}", digest_text))
    counts: Counter[str] = Counter()
    in_stack = False
    for line in raw_lines:
        if "Traceback (most recent call last)" in line:
            # One Python problem spans this header, a stack, and a final message. Count the
            # header here and check the message for facts without counting it again.
            counts["error"] += 1
            in_stack = True
            continue
        if in_stack and (not line or line.startswith((" ", "\t"))):
            continue
        level = "error" if in_stack else severity(line)
        if level is None:
            continue
        counts[level] += not in_stack
        in_stack = False
        missing += [f"{path}:{n}" for path, n in locations(line) if (path, n) not in printed]
        missing += [code for code in _CODE.findall(line) if code not in digest_text]
        # Does every word of the message survive somewhere? This does not depend on the grouping
        # rules, so it catches a bad pattern that swallows part of a message.
        missing += [w for w in re.findall(r"[^\W\d]{4,}", _CLOCK.sub("", line)) if w not in words]
        if level == "error":
            body = _LOCATION.sub("", _CLOCK.sub("", line))
            missing += [
                v[1:-1] for v in _VARIABLE.findall(body) if v.startswith(_QUOTES) and v[1:-1] not in digest_text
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
    kept_outcomes = list(outcomes.items())
    if len(kept_outcomes) > 12:
        out.append(f"outcomes: showing last 12 of {len(kept_outcomes)}")
        kept_outcomes = kept_outcomes[-12:]
    out += [f"outcome L{number}: {body}" for body, number in kept_outcomes]
    for level in ("error", "warning"):
        printed: list[tuple[object, Problem]] = []
        for problem in problems:
            if problem.severity == level:
                footprint = _footprint(problem)
                twin = next(
                    (p for f, p in printed if f == footprint and any(v.places for v in p.variants.values())), None
                )
                out += _print_problem(problem, twin)
                if twin is None:
                    printed.append((footprint, problem))
    shown = [(shape, times) for shape, times in quiet.most_common(quiet_templates) if times > 1]
    for shape, times in shown:
        number, body = example[shape]
        out.append(f"info x{times} e.g. L{number}: {body[:160]}")
    # A line said once among thousands is often the anomaly, so show the rare end as well.
    common = {shape for shape, _ in shown}
    rare = [shape for shape, times in quiet.items() if times == 1 and shape not in common][:quiet_templates]
    out += [f"once L{example[shape][0]}: {example[shape][1][:160]}" for shape in rare]
    if hidden := [times for shape, times in quiet.items() if shape not in common and shape not in rare]:
        out.append(f"info: {sum(hidden)} more lines in {len(hidden)} other shapes, not shown")

    digest_text = "\n".join(out) + "\n"
    missing = audit(lines, digest_text)
    if missing:
        return unchanged(f"audit failed, {len(missing)} facts missing, first: {missing[0]}")
    tokens = count(digest_text)
    if tokens >= raw_tokens:
        return unchanged("the digest would be larger")
    return Distilled(digest_text, raw_tokens, tokens, True, "audit passed")
