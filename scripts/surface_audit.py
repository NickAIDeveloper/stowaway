"""Weigh what is on board before anyone speaks: tool definitions and skill descriptions.

A tool definition is sent with every call, whether or not the tool is used. Pan et al. (2026)
measured coding harnesses that differ twofold in cost with no detectable gap in success, and put
much of it down to system prompts, tool definitions, and context sent again on every call. Chen
and Shi (2026) found filtering definitions to be the one compression that saved money every time.

Removing them all is not the answer. A tool that has to be looked up costs an extra call, which
re-reads the whole context. So each definition gets its own price, from ``fare.pin_or_defer``,
using how often this team's transcripts show it in use.

The audit reports
    * what the surface costs one session, and which servers it comes from
    * which definitions to keep pinned and which to load on demand
    * definitions and skill descriptions that say nearly the same thing
    * whether two copies of a catalogue differ in content or only in byte order

Skills are treated differently from tools. Their bodies already load on demand, so only the
description is standing cost, and the advice is limited to near-duplicates.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from cache_linter import common_prefix
from fare import GROK_4_7, Prices, kappa, pin_or_defer
from tokens import TokenCounter
from transcripts import Session

# Deferring needs one search tool in the prompt. The saving has to cover it.
SEARCH_TOOL_TOKENS: Final = 150

# With fewer observed sessions than this, every tool that was called stays pinned and the report
# says that its estimates are tentative.
SMALL_SAMPLE: Final = 3
# One-sided 95% confidence. See highest_plausible_use.
CONFIDENCE_Z: Final = 1.645

# How a call looks inside an assistant message. A bare mention such as "I will not use idle_1(x)" is
# not one. The lookbehind starts each search at the front of a name. Without it, a long unbroken
# string is searched again from each of its characters, and 40 KB takes 11 seconds.
_CALL: Final = re.compile(
    # name({...}), name("..."), name(), name(key=1), or anything called at the start of a line
    r"(?<![\w.-])([\w.-]+)\((?=\s{0,20}(?:[\[{\"')]|\\\"|\w{1,60}=))|^[ \t]{0,20}([\w.-]+)\("
    # A tool reached through a wrapper shows up only as a value in the wrapper's arguments.
    r"|\"(?:tool|function|action|name|(?:tool|function|recipient)_?name)\\?\"\s{0,20}:\s{0,20}\\?\"([\w.-]+)\\?\"",
    re.IGNORECASE | re.MULTILINE,
)


class CatalogError(ValueError):
    """A tool or skill catalogue could not be read."""


@dataclass(frozen=True, slots=True)
class Item:
    """One thing that sits in every prompt."""

    kind: Literal["tool", "skill"]
    name: str
    source: str  # the server or folder it came from
    text: str  # as sent
    description: str

    @property
    def stub(self) -> str:
        """What stays behind when the definition is deferred: a name and one sentence."""
        first = re.split(r"(?<=[.!?])\s", self.description.strip(), maxsplit=1)[0]
        return f"{self.name}: {first[:120]}"


# --- reading catalogues ------------------------------------------------------------------------


def _tools(value: object, source: str) -> Iterator[Item]:
    """Accept MCP tools/list results, function-calling arrays, and {server: tools} maps."""
    if isinstance(value, list):
        for entry in value:
            yield from _tools(entry, source)
    elif isinstance(value, dict):
        inner = value.get("function")
        body: dict[str, Any] = inner if isinstance(inner, dict) else value
        if isinstance(body.get("name"), str) and not isinstance(value.get("tools"), list):
            server = str(value.get("server") or value.get("namespace") or source)
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            yield Item("tool", body["name"], server, text, str(body.get("description") or ""))
        elif isinstance(value.get("tools"), list):
            yield from _tools(value["tools"], str(value.get("server") or value.get("name") or source))
        else:
            for key, child in value.items():
                if isinstance(child, (list, dict)):
                    yield from _tools(child, source if key in ("result", "servers") else str(key))


_FRONT_MATTER: Final = re.compile(r"\A---\n(.*?)\n---", re.DOTALL)
_FIELD: Final = re.compile(r"^(name|description):[ \t]*[>|]?-?[ \t]*(.*(?:\n[ \t]+.*)*)", re.MULTILINE)


def _skill(path: Path) -> Item | None:
    front = _FRONT_MATTER.match(path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n"))
    if not front:
        return None
    fields = {key: " ".join(value.split()).strip("\"'") for key, value in _FIELD.findall(front[1])}
    name, description = fields.get("name") or path.parent.name, fields.get("description", "")
    return Item("skill", name, "skills", f"{name}: {description}", description)


def load_catalog(paths: Iterable[str | Path]) -> list[Item]:
    """Read tool catalogues (.json) and skills (.md files, or folders that hold SKILL.md files)."""
    items: list[Item] = []
    for path in map(Path, paths):
        if path.is_dir():
            # A link inside the folder could point at any file on the computer, so skip them all.
            files = sorted(file for file in path.rglob("SKILL.md") if file.is_file() and not file.is_symlink())
            items += [item for file in files if (item := _skill(file))]
        elif path.suffix == ".md":
            items += [item] if (item := _skill(path)) else []
        else:
            try:
                items += _tools(json.loads(path.read_text(encoding="utf-8")), path.stem)
            except json.JSONDecodeError as error:
                raise CatalogError(f"{path}: not JSON ({error.msg})") from error
    if not items:
        raise CatalogError("no tool definitions or skills found")
    return items


# --- how the team uses them ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Usage:
    """What a typical session looks like, and in how many sessions each item was used."""

    sessions: int
    calls: float
    context: float
    used_in: dict[str, int]
    rides: dict[str, float]  # calls left after first use, summed over the sessions that used it

    def probability(self, name: str) -> float:
        """Chance that the next session uses this item, by Laplace's rule of succession.

        Three quiet sessions do not prove that a tool is dead. With no sessions at all this
        returns one half, and little gets deferred.
        """
        return (self.used_in.get(name, 0) + 1) / (self.sessions + 2)

    def rides_after_first_use(self, name: str) -> float:
        """Calls a loaded copy would ride, with halfway through a session as the opening guess."""
        return (self.rides.get(name, 0.0) + (self.calls + 1) / 2) / (self.used_in.get(name, 0) + 1)

    def highest_plausible_use(self, name: str) -> float:
        """Upper end of the use rate the sessions still allow, by Wilson's 95% one-sided bound.

        Laplace's rule is a fair guess and a poor verdict: a tool used in 3 of 3 sessions scores 80%.
        This bound is 1 for a tool used in every session, however many there are, and closes in on the
        observed rate as sessions accumulate.
        """
        n, used = self.sessions, self.used_in.get(name, 0)
        if used >= n:
            return 1.0
        rate, z2 = used / n, CONFIDENCE_Z**2
        spread = CONFIDENCE_Z * math.sqrt(rate * (1 - rate) / n + z2 / (4 * n * n))
        return (rate + z2 / (2 * n) + spread) / (1 + z2 / n)


def observe(sessions: Sequence[Session], items: Sequence[Item], count: TokenCounter) -> Usage:
    names = {item.name for item in items}
    # A transcript in which the bot never spoke made no calls, so it says nothing about its tools.
    sessions = [session for session in sessions if session.calls]
    used: dict[str, int] = defaultdict(int)
    rides: dict[str, float] = defaultdict(float)
    calls, context = 0, 0
    for session in sessions:
        size, call, first = 0, 0, dict[str, int]()
        for event in session.events:
            if event.kind == "assistant":
                call += 1
                context += size
                for name in names & {name for groups in _CALL.findall(event.text) for name in groups if name}:
                    first.setdefault(name, call)
            elif event.tool in names:
                first.setdefault(event.tool, max(1, call))
            size += count(event.text)
        calls += call
        for name, at in first.items():
            used[name] += 1
            rides[name] += max(1, call - at + 1)
    if not calls:
        return Usage(0, 20.0, 20_000.0, {}, {})
    return Usage(len(sessions), calls / len(sessions), context / calls, dict(used), dict(rides))


# --- the audit ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Verdict:
    item: Item
    tokens: int
    use: float
    threshold: float
    saving: float  # uncached-token units per session; positive only when deferring wins
    used_in: int = 0  # observed sessions that called this tool
    held: bool = False  # used too often, or seen too little, to defer whatever the estimate says


@dataclass(frozen=True, slots=True)
class SurfaceReport:
    verdicts: list[Verdict]
    twins: list[tuple[str, str, float]]
    usage: Usage
    dollars_per_session: float
    saved_per_session: float
    counter: str

    @property
    def tokens(self) -> int:
        return sum(v.tokens for v in self.verdicts)

    @property
    def deferred(self) -> list[Verdict]:
        """Empty when the total would not pay for the search tool that deferring needs."""
        return [v for v in self.verdicts if v.saving > 0] if self.saved_per_session > 0 else []

    @property
    def small_sample(self) -> bool:
        return 0 < self.usage.sessions < SMALL_SAMPLE

    @property
    def held(self) -> list[Verdict]:
        """Tools the estimate alone would defer, kept pinned because the sessions do not support it."""
        return [v for v in self.verdicts if v.held]


_WORD: Final = re.compile(r"[a-z]{3,}")


def _twins(items: Sequence[Item], alike: float = 0.6) -> list[tuple[str, str, float]]:
    """Pairs whose descriptions share most of their words, by Jaccard similarity."""
    bags = [set(_WORD.findall(item.description.lower())) for item in items]
    pairs = []
    for a, left in enumerate(bags):
        for b in range(a + 1, len(bags)):
            right = bags[b]
            if min(len(left), len(right)) < 5 or items[a].kind != items[b].kind:
                continue
            # Sizes alone bound the similarity, which skips most pairs without a set operation.
            if min(len(left), len(right)) < alike * max(len(left), len(right)):
                continue
            score = len(left & right) / len(left | right)
            if score >= alike:
                names = [f"{items[i].source}/{items[i].name}" for i in (a, b)]
                pairs.append((names[0], names[1], score))
    return sorted(pairs, key=lambda pair: -pair[2])


def audit_surface(
    items: Sequence[Item], count: TokenCounter, sessions: Sequence[Session] = (), *, prices: Prices = GROK_4_7
) -> SurfaceReport:
    usage = observe(sessions, items, count)
    carried = usage.calls * kappa(1.0, prices)
    verdicts = []
    for item in items:
        tokens, use = count(item.text), usage.probability(item.name)
        if item.kind == "skill":
            verdicts.append(Verdict(item, tokens, use, 0.0, 0.0))
            continue
        choice = pin_or_defer(
            tokens,
            stub=count(item.stub),
            calls=usage.calls,
            context=usage.context,
            use_probability=use,
            rides=usage.rides_after_first_use(item.name),
            prices=prices,
        )
        seen = usage.used_in.get(item.name, 0)
        saving = choice.pin - choice.defer
        # Defer a tool that was called only when the sessions rule out use at the break-even rate. A
        # tool called in every session is never deferred: that would add a lookup to every session.
        doubtful = usage.sessions < SMALL_SAMPLE or usage.highest_plausible_use(item.name) >= choice.threshold
        held = seen > 0 and saving > 0 and doubtful
        verdicts.append(Verdict(item, tokens, use, choice.threshold, 0.0 if held else saving, seen, held))
    # Held tools have a saving of zero, so they are not counted as money saved by deferring.
    saved = sum(v.saving for v in verdicts if v.saving > 0) - SEARCH_TOOL_TOKENS * carried
    unit = prices.miss / 1e6
    return SurfaceReport(
        sorted(verdicts, key=lambda v: (-v.saving, -v.tokens, v.item.name)),
        _twins(items),
        usage,
        sum(v.tokens for v in verdicts) * carried * unit,
        max(0.0, saved) * unit,
        count.name,
    )


def surface_report(result: SurfaceReport, *, top: int = 10) -> str:
    usage = result.usage
    basis = f"{usage.sessions} sessions" if usage.sessions else "assumed session shape, no transcripts given"
    rows = [
        f"{len(result.verdicts)} tools and skills put {result.tokens:,} tokens in every call. "
        f"At {usage.calls:.0f} calls a session that is ${result.dollars_per_session:.4f} ({basis}).",
    ]
    by_source: dict[str, list[int]] = defaultdict(list)
    for verdict in result.verdicts:
        by_source[verdict.item.source].append(verdict.tokens)
    for source, sizes in sorted(by_source.items(), key=lambda kv: -sum(kv[1]))[:top]:
        rows.append(f"  {source}: {sum(sizes):,} tokens, {len(sizes)} items")
    if result.small_sample:
        sessions = f"{usage.sessions} session" + ("s" if usage.sessions != 1 else "")
        called = sum(1 for v in result.verdicts if v.item.kind == "tool" and v.used_in > 0)
        rows.append(
            f"Only {sessions} observed, so the use estimates are tentative. "
            f"{called} tools were called in the observed sessions and stay pinned."
        )
    elif result.held:
        rows.append(
            f"{len(result.held)} called tools stay pinned although the estimate alone would defer them: "
            "they were used in every session, or often enough that deferring could cost more."
        )
    if deferred := result.deferred:
        rows.append(
            f"Load {len(deferred)} on demand and keep the rest pinned: saves ${result.saved_per_session:.4f} a session, "
            f"after paying for a {SEARCH_TOOL_TOKENS}-token search tool."
        )
        for v in deferred[:top]:
            rows.append(
                f"  defer {v.item.source}/{v.item.name}: {v.tokens:,} tokens, "
                f"about {v.use:.0%} likely to be used, worth deferring below {v.threshold:.0%}"
                + (f", called in {v.used_in} of {usage.sessions} sessions" if usage.sessions else "")
            )
        if len(deferred) > top:
            rows.append(f"  and {len(deferred) - top} more")
    else:
        rows.append("Nothing is worth loading on demand.")
    rows += [f"  near-duplicates ({score:.0%} of words shared): {a} and {b}" for a, b, score in result.twins[:top]]
    rows.append(f"Counted with {result.counter}. A prompt cache is assumed to hold between calls.")
    return "\n".join(rows) + "\n"


def compare_catalogs(old: str, new: str, count: TokenCounter) -> str:
    """Say whether two serialised catalogues differ in content, or only in their bytes.

    Mao (2026) lists reordered JSON keys among the silent ways to lose a prompt cache. The tools
    are the same, nothing fails, and every token after the first moved key is read uncached.
    """
    if old == new:
        return "byte-identical"
    kept, total = count(new[: common_prefix(old, new)]), count(new)
    try:
        before, after = ([*_tools(json.loads(text), "")] for text in (old, new))
    except json.JSONDecodeError as error:
        raise CatalogError(f"not JSON ({error.msg})") from error

    def content(items: list[Item]) -> list[str]:
        return sorted(json.dumps(json.loads(item.text), sort_keys=True) for item in items)

    cause = (
        "same tools in different bytes. Serialise with sorted keys and a fixed tool order"
        if content(before) == content(after)
        else "the tools themselves changed. Add new tools at the end"
    )
    return f"{kept:,} of {total:,} tokens stay cached: {cause}"
