"""Decide where to look before looking: usage triage, then the routine fleet.

Reading a teammate's transcript costs tokens too. An audit that reads everything can cost more
than it finds. So this module works from two cheap lists that a Grok Bot can already get.

    CheckSubscriptionUsage    shares of usage by bot and routine    ->  ``triage``
    ListRoutines              every teammate's scheduled work       ->  ``audit_fleet``

Triage picks the few bots that make up most of the usage, and says when routines are too small a
share to be worth auditing. The fleet audit finds routines that poll, wake for nothing, repeat
each other, or start side by side, and turns a schedule into a question an owner can answer.

Other platforms can supply the same facts by hand. The formats are plain text and plain JSON.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Final, TypedDict

from cache_linter import lint
from fare import event_rate, implied_value_of_an_hour
from replay import Pricing, replay
from tokens import TokenCounter
from transcripts import Session
from waste_profiler import found_nothing

# --- triage --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Burner:
    name: str
    share: float
    routine_share: float


_ROW: Final = re.compile(r"^(?P<indent>\s*)- (?P<name>.+): (?P<less><?)(?P<percent>\d+(?:\.\d+)?)%")
_NOT_ONE = ("other bots", "other routines", "not from a routine")


def parse_usage(text: str) -> list[Burner]:
    """Read the bot-then-routine breakdown that CheckSubscriptionUsage prints, largest first."""
    shares: dict[str, float] = {}
    routines: dict[str, float] = defaultdict(float)
    bot = ""
    for line in text.splitlines():
        if not (row := _ROW.match(line)):
            continue
        # "<1%" could be anything below one. Half is the middle.
        share = float(row["percent"]) / 100 * (0.5 if row["less"] else 1.0)
        if not row["indent"]:
            bot = row["name"]
            shares[bot] = share
        elif bot and row["name"].lower() != "not from a routine":
            routines[bot] += share
    if not shares:
        raise ValueError("no '- name: 12%' rows found; paste the usage breakdown by bot and routine")
    return sorted((Burner(n, s, min(s, routines[n])) for n, s in shares.items()), key=lambda b: -b.share)


@dataclass(frozen=True, slots=True)
class Triage:
    read: list[Burner]
    skip: list[Burner]
    covered: float
    routine_share: float

    @property
    def audit_routines(self) -> bool:
        return self.routine_share >= 0.1


def triage(burners: Sequence[Burner], *, cover: float = 0.6, most: int = 3) -> Triage:
    """Pick the fewest bots that reach ``cover`` of usage, and never more than ``most``."""
    named = [b for b in burners if b.name.lower() not in _NOT_ONE]
    read: list[Burner] = []
    covered = 0.0
    for burner in named:
        if covered >= cover or len(read) == most:
            break
        read.append(burner)
        covered += burner.share
    return Triage(read, named[len(read) :], covered, sum(b.routine_share for b in burners))


def triage_report(result: Triage) -> str:
    rows = [f"Read these first. They are {result.covered:.0%} of usage:"]
    rows += [
        f"  {b.name}: {b.share:.0%}, "
        + ("mostly routines" if b.routine_share > b.share / 2 else "mostly chats and tasks, so read its transcript")
        for b in result.read
    ]
    if result.skip:
        rows.append(f"Skip {len(result.skip)} smaller bots this time.")
    share = f"Routines are about {result.routine_share:.0%} of usage. "
    rows.append(
        share + ("Audit the fleet too." if result.audit_routines else "Fixing schedules will not move the total.")
    )
    return "\n".join(rows) + "\n"


# --- schedules -----------------------------------------------------------------------------------


class RoutineRecord(TypedDict, total=False):
    """One line of the fleet file. Give a cron, an interval in minutes, or mark it as an event."""

    bot: str
    name: str
    prompt: str
    cron: str
    every_minutes: float
    event: str
    enabled: bool


_DAYS: Final = {name: n for n, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}
_MONTHS: Final = {
    name: n
    for n, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)
}
_WEEKS: Final = 52
_FIRST_SUNDAY: Final = date(2026, 1, 4)  # any Sunday would do


def _field(spec: str, low: int, high: int, names: dict[str, int] | None = None) -> set[int]:
    """One cron field: ``*``, ``5``, ``1-5``, ``*/15``, ``1-30/5``, ``mon,wed``."""

    def number(token: str) -> int:
        value = (names or {}).get(token.lower())
        value = int(token) if value is None else value
        if not low <= value <= high:
            raise ValueError(f"{token} is outside {low}-{high}")
        return value

    chosen: set[int] = set()
    for part in spec.split(","):
        span, _, step = part.partition("/")
        if span == "*":
            start, end = low, high
        elif "-" in span:
            start, end = map(number, span.split("-", 1))
        else:
            start = number(span)
            end = high if step else start
        if start > end or (step and int(step) < 1):
            raise ValueError(f"bad range {part!r}")
        chosen.update(range(start, end + 1, int(step or 1)))
    return chosen


@dataclass(frozen=True, slots=True)
class Schedule:
    minutes: frozenset[int]  # minutes of the day
    days: frozenset[int]  # days in a sample year of 52 weeks, counted from a Sunday

    @property
    def runs_per_week(self) -> float:
        return len(self.minutes) * len(self.days) / _WEEKS

    def starts_with(self, other: Schedule) -> bool:
        """Do most of the rarer schedule's runs begin at the same minute as the other's?"""
        shared = len(self.minutes & other.minutes) * len(self.days & other.days)
        fewest = min(len(s.minutes) * len(s.days) for s in (self, other))
        return fewest > 0 and shared / fewest > 0.5


def parse_cron(cron: str) -> Schedule:
    """Expand a five-field cron line over a sample year.

    When both the day of the month and the day of the week are restricted, cron runs on either.
    """
    fields = cron.split()
    if len(fields) != 5:
        raise ValueError(f"expected five cron fields, got {cron!r}")
    minute, hour = _field(fields[0], 0, 59), _field(fields[1], 0, 23)
    of_month, month = _field(fields[2], 1, 31), _field(fields[3], 1, 12, _MONTHS)
    of_week = {day % 7 for day in _field(fields[4], 0, 7, _DAYS)}
    either = fields[2] != "*" and fields[4] != "*"
    days = set()
    for offset in range(7 * _WEEKS):
        day = _FIRST_SUNDAY + timedelta(days=offset)
        in_month, in_week = day.day in of_month, offset % 7 in of_week
        if day.month in month and (in_month or in_week if either else in_month and in_week):
            days.add(offset)
    return Schedule(frozenset(h * 60 + m for h in hour for m in minute), frozenset(days))


# --- the fleet ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Routine:
    bot: str
    name: str
    prompt: str
    schedule: Schedule | None  # None for events and for schedules we could not read
    runs_per_week: float | None
    event: bool

    @property
    def label(self) -> str:
        return f"{self.bot}/{self.name}"

    @cached_property
    def shingles(self) -> set[tuple[str, ...]]:
        """Overlapping three-word runs, the usual fingerprint for near-duplicate text."""
        words = re.findall(r"[a-z0-9]+", self.prompt.lower())
        return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def _routine(record: RoutineRecord) -> Routine:
    bot, name, prompt = (str(record.get(key) or "") for key in ("bot", "name", "prompt"))
    schedule, runs = None, None
    cron, every = record.get("cron"), record.get("every_minutes")
    if cron is not None and not isinstance(cron, str):
        raise ValueError(f"cron must be text such as \"0 9 * * *\", got {cron!r}")
    if every is not None and (isinstance(every, bool) or not isinstance(every, (int, float))):
        raise ValueError(f"every_minutes must be a number, got {every!r}")
    if cron:
        schedule = parse_cron(cron)
        runs = schedule.runs_per_week
    elif every:
        if every <= 0:
            raise ValueError("every_minutes must be positive")
        runs = 7 * 24 * 60 / every
    return Routine(bot or "unknown", name or "unnamed", prompt, schedule, runs, bool(record.get("event")))


def load_routines(path: str | Path) -> list[Routine]:
    """Read a JSON list of ``RoutineRecord``. Disabled routines cost nothing and are left out."""
    data: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("routines")
    if not isinstance(data, list) or not all(isinstance(entry, dict) for entry in data):
        raise ValueError(f"{path}: expected a JSON list of routines")
    routines = []
    for number, record in enumerate(data, 1):
        if record.get("enabled", True):
            try:
                routines.append(_routine(record))
            except (TypeError, ValueError) as error:
                raise ValueError(f"{path}: routine {number}: {error}") from error
    return routines


@dataclass(frozen=True, slots=True)
class Evidence:
    """What transcripts show about one routine."""

    runs: int
    empty: int
    dollars_per_run: float

    @property
    def dollars_per_useful_run(self) -> float:
        return self.dollars_per_run * self.runs / (self.runs - self.empty) if self.runs > self.empty else float("inf")


def gather_evidence(sessions: Sequence[Session], pricing: Pricing) -> dict[str, Evidence]:
    """Runs, empty runs, and mean cost per routine, keyed by ``bot/name``."""
    grouped: dict[str, list[Session]] = defaultdict(list)
    for session in sessions:
        if session.routine:
            grouped[f"{session.agent}/{session.routine}"].append(session)
    return {
        label: Evidence(
            len(runs), sum(found_nothing(run, pricing.count) for run in runs), replay(runs, pricing).dollars / len(runs)
        )
        for label, runs in grouped.items()
    }


@dataclass(frozen=True, slots=True)
class FleetFinding:
    kind: str
    who: str
    advice: str
    weight: float  # runs a week affected, or dollars a week where transcripts give a price


_WATCHES: Final = re.compile(r"\b(?:check|monitor|watch|poll|look (?:for|at)|scan|see (?:if|whether))\b", re.IGNORECASE)
# The prompt has to say both that there may be nothing, and that the run should then stop.
_NOTHING: Final = re.compile(
    r"\b(?:if|when|unless)\b[^.\n]{0,60}\b(?:no|none|nothing|not|empty|unchanged|new)\b", re.IGNORECASE
)
_STOPS: Final = re.compile(
    r"\b(?:end|stop|exit|quit|skip|finish|stay (?:silent|quiet)|do nothing|without (?:sending|messaging|a message)"
    r"|(?:do not|don't) (?:send|post|message|reply|report))\b",
    re.IGNORECASE,
)
_POLLING_RUNS: Final = 84.0  # a week: every two hours, day and night


def audit_fleet(
    routines: Sequence[Routine], count: TokenCounter, evidence: dict[str, Evidence] | None = None
) -> list[FleetFinding]:
    """Every problem found, heaviest first. Each routine is judged on its own text and schedule."""
    seen = evidence or {}
    findings: list[FleetFinding] = []

    def add(kind: str, who: str, advice: str, runs: float) -> None:
        findings.append(FleetFinding(kind, who, advice, runs))

    for r in routines:
        runs = r.runs_per_week or 0.0
        if r.runs_per_week is None and not r.event:
            add("unknown schedule", r.label, "no cron, interval, or event given, so its cost is unknown", 0.0)
        if runs >= _POLLING_RUNS and _WATCHES.search(r.prompt):
            add("polling", r.label, f"wakes {runs:,.0f} times a week to look. Use an event trigger if one exists", runs)
        # A routine that always produces something, such as a weekly report, needs no quiet exit.
        if _WATCHES.search(r.prompt) and not (_NOTHING.search(r.prompt) and _STOPS.search(r.prompt)):
            add("no quiet exit", r.label, "does not say to stop in silence when there is nothing to do", runs)
        if r.prompt and (issues := lint(r.prompt, count).findings):
            names = ", ".join(sorted({issue.rule for issue in issues}))
            add("volatile prompt", r.label, f"contains {names}. Fetch live values with a tool instead", runs)
        if (e := seen.get(r.label)) and e.empty and runs:
            hours = 7 * 24 / runs
            worth = implied_value_of_an_hour(e.dollars_per_run, event_rate(e.runs, e.empty, hours), hours)
            useful = f"${e.dollars_per_useful_run:.4f} per useful run" if e.runs > e.empty else "no useful run yet"
            advice = (
                f"{e.empty} of {e.runs} runs found nothing; {useful}. This schedule only makes sense if hearing "
                f"an hour sooner is worth ${worth:.4f}"
            )
            add("empty runs", r.label, advice, runs * e.empty / e.runs)
    findings += _pairs(routines)
    return sorted(findings, key=lambda f: (-f.weight, f.kind, f.who))


def _pairs(routines: Sequence[Routine], alike: float = 0.5) -> Iterable[FleetFinding]:
    for index, a in enumerate(routines):
        for b in routines[index + 1 :]:
            runs = min(a.runs_per_week or 0.0, b.runs_per_week or 0.0)
            who = f"{a.label} and {b.label}"
            union = len(a.shingles | b.shingles)
            score = len(a.shingles & b.shingles) / union if union else 0.0
            if score >= alike:
                yield FleetFinding("same job twice", who, f"prompts are {score:.0%} alike. Keep one", runs)
            elif a.bot == b.bot and a.schedule and b.schedule and a.schedule.starts_with(b.schedule):
                advice = "same bot, same minute. One run doing both would load its context once"
                yield FleetFinding("start together", who, advice, runs)


def fleet_report(routines: Sequence[Routine], findings: Sequence[FleetFinding], *, top: int = 10) -> str:
    known = sum(r.runs_per_week or 0.0 for r in routines)
    rows = [f"{len(routines)} active routines, about {known:,.0f} scheduled runs a week."]
    if not findings:
        return rows[0] + " Nothing to fix.\n"
    rows += [f"  {f.kind}: {f.who}. {f.advice}." for f in findings[:top]]
    if len(findings) > top:
        rows.append(f"  and {len(findings) - top} smaller findings")
    return "\n".join(rows) + "\n"
