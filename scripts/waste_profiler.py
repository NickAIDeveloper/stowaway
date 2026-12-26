"""Find what a team could stop carrying, and price each fix by making it.

Two rules keep the numbers honest.

Savings are re-priced, never summed. Each fix edits a copy of the transcripts, and the same
pricing code runs on the copy. Fixes are applied one after another, so a log that is both
duplicated and unpruned is saved once. A fix can come out negative, and is then dropped. Dai and
Liu (2026) replay recorded traffic to price a cache policy. This replays it to price each fix.

The replay assumes the agents would behave the same way afterwards. Yang et al. (2026) and
Satish et al. (2026) show that shorter context can change behaviour and even raise cost. Treat
these figures as a price on what was carried, and confirm with billed usage after a change.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

from cache_linter import repartition
from context_distiller import distill_log
from fare import GROK_4_7, Prices, Receiver, eviction_calls, ship_or_point
from replay import Bill, Pricing, charges_by_origin, replay
from tokens import TokenCounter
from transcripts import Session

# --- fixes ----------------------------------------------------------------------------------------
#
# Each fix takes sessions and returns edited sessions plus what it touched. A fix must produce the
# exact text the agent would see, including the pointer or digest that replaces something. That
# is what makes re-pricing mean something.


@dataclass(frozen=True, slots=True)
class Site:
    session: str
    agent: str
    origin: str
    event: int
    tokens: int
    note: str


Fix = Callable[[Sequence[Session], Pricing], tuple[list[Session], list[Site]]]

_MIN_TOKENS: Final = 80  # below this, a pointer costs about as much as what it replaces


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


_FOUND_NOTHING: Final = re.compile(
    r"^\W*(?:no (?:new|changes?|updates?|action|items?|messages?|issues?)|nothing (?:new|to)|all (?:clear|quiet|good)|no-?op|skip(?:ped|ping)?|ok)\b",
    re.IGNORECASE,
)


def found_nothing(session: Session, count: TokenCounter) -> bool:
    """True for a routine run whose last message is short and says nothing happened."""
    last = next((e for e in reversed(session.events) if e.kind == "assistant"), None)
    return bool(session.routine and last and count(last.text) <= 60 and _FOUND_NOTHING.search(last.text))


def fix_empty_wakes(sessions: Sequence[Session], pricing: Pricing) -> tuple[list[Session], list[Site]]:
    """Drop routine runs that ended by saying nothing happened.

    Assumes the routine moves to an event trigger or a cheap script check, so an empty wake
    never reaches the model.
    """
    kept, sites = [], []
    for session in sessions:
        if found_nothing(session, pricing.count):
            spent = sum(pricing.count(e.text) for e in session.events)
            sites.append(Site(session.id, session.agent, f"routine:{session.routine}", 0, spent, "woke, found nothing"))
        else:
            kept.append(session)
    return kept, sites


def fix_prefix_busts(sessions: Sequence[Session], pricing: Pricing) -> tuple[list[Session], list[Site]]:
    """Move volatile lines in system prompts and routine openings to the end of that text."""
    out, sites = [], []
    for session in sessions:
        texts: dict[int, str] = {}
        for index, event in enumerate(session.events):
            opening = event.kind == "user" and session.routine and index <= 1
            if event.kind == "system" or opening:
                fixed = repartition(event.text)
                if fixed != event.text:
                    texts[index] = fixed
                    sites.append(
                        Site(
                            session.id,
                            session.agent,
                            event.origin,
                            index,
                            pricing.count(event.text),
                            "volatile line above stable text",
                        )
                    )
        out.append(session.with_texts(texts))
    return out, sites


def _drop_seen(text: str, seen: dict[str, int], count: TokenCounter) -> tuple[str, int]:
    """Replace runs of lines already in this context with a pointer to the first copy.

    Only runs worth ``_MIN_TOKENS`` go. A lone repeated brace or import is cheap and useful.
    """
    lines, out, saved, index = text.split("\n"), [], 0, 0
    while index < len(lines):
        end = index
        while end < len(lines) and (not lines[end].strip() or lines[end] in seen):
            end += 1
        run = "\n".join(lines[index:end])
        size = count(run)
        if size >= _MIN_TOKENS:
            first = min(seen[line] for line in lines[index:end] if line.strip())
            out.append(f"[{end - index} lines unchanged, already above in event {first}, sha {_sha(run)}]")
            saved += size
        else:
            out += lines[index:end]
        if end < len(lines):
            out.append(lines[end])
        index = end + 1
    return "\n".join(out), saved


def fix_duplicates(sessions: Sequence[Session], pricing: Pricing) -> tuple[list[Session], list[Site]]:
    """Within one session, send only the lines this context does not already hold."""
    out, sites = [], []
    for session in sessions:
        seen: dict[str, int] = {}
        texts: dict[int, str] = {}
        for index, event in enumerate(session.events):
            if event.kind in ("tool", "relay", "user"):
                fixed, saved = _drop_seen(event.text, seen, pricing.count)
                if saved and pricing.count(fixed) < pricing.count(event.text):
                    texts[index] = fixed
                    sites.append(Site(session.id, session.agent, event.origin, index, saved, "already in this context"))
            for line in event.text.split("\n"):
                if line.strip():
                    seen.setdefault(line, index)
        out.append(session.with_texts(texts))
    return out, sites


def fix_relays(
    sessions: Sequence[Session], pricing: Pricing, open_probability: float = 0.5
) -> tuple[list[Session], list[Site]]:
    """Replace a body broadcast to several teammates with a pointer, where the model favours it.

    A body sent to K agents rides K contexts. When everyone relays to everyone, that grows with
    the square of the team. Zhang et al. (AgentPrune, 2024) named this communication redundancy
    and pruned the message graph. We keep every message and change what it carries.
    """
    audience: dict[str, set[str]] = defaultdict(set)
    for session in sessions:
        for event in session.events:
            if event.kind == "relay":
                audience[_sha(event.text)].add(session.agent)
    out, sites = [], []
    for session in sessions:
        texts: dict[int, str] = {}
        remaining, context = session.calls, 0
        for index, event in enumerate(session.events):
            size = pricing.count(event.text)
            if event.kind == "assistant":
                remaining -= 1
            elif event.kind == "relay" and size >= 4 * _MIN_TOKENS and len(audience[_sha(event.text)]) > 1:
                first = next((line.strip() for line in event.text.split("\n") if line.strip()), "")
                pointer = f"{first[:160]}\n[full text: cargo {_sha(event.text)}, {size} tokens; open it if you need it]"
                choice = ship_or_point(
                    size,
                    Receiver(session.agent, remaining, context, open_probability),
                    pointer=pricing.count(pointer),
                    prices=pricing.prices,
                )
                if choice.verdict == "point":
                    texts[index] = pointer
                    sites.append(
                        Site(
                            session.id,
                            session.agent,
                            event.origin,
                            index,
                            size,
                            f"sent to {len(audience[_sha(event.text)])} bots; pointer wins below {choice.threshold:.0%} opened",
                        )
                    )
            context += size
        out.append(session.with_texts(texts))
    return out, sites


def _reopen_cost(
    before: Sequence[Session], after: Sequence[Session], pricing: Pricing, open_probability: float
) -> float:
    """Expected dollars spent opening the pointers that ``fix_relays`` created."""
    total = 0.0
    for old, new in zip(before, after, strict=True):
        remaining, context = old.calls, 0
        for a, b in zip(old.events, new.events, strict=True):
            if a.kind == "assistant":
                remaining -= 1
            if a.text != b.text:
                size, pointer = pricing.count(a.text), pricing.count(b.text)
                receiver = Receiver("", remaining, context, open_probability)
                units = ship_or_point(size, receiver, pointer=pointer, prices=pricing.prices)
                closed = ship_or_point(
                    size, replace(receiver, open_probability=0.0), pointer=pointer, prices=pricing.prices
                )
                total += (units.point - closed.point) * pricing.prices.miss / 1e6
            context += pricing.count(b.text)
    return total


def fix_raw_logs(sessions: Sequence[Session], pricing: Pricing) -> tuple[list[Session], list[Site]]:
    """Digest log dumps with the audited distiller. A log it refuses stays as it is."""
    out, sites = [], []
    for session in sessions:
        texts: dict[int, str] = {}
        for index, event in enumerate(session.events):
            if event.kind in ("tool", "relay") and pricing.count(event.text) >= 4 * _MIN_TOKENS:
                result = distill_log(event.text, pricing.count, source=f"event {index}")
                if result.changed and result.reduction > 0.3:
                    texts[index] = result.text
                    sites.append(
                        Site(
                            session.id,
                            session.agent,
                            event.origin,
                            index,
                            result.raw_tokens - result.tokens,
                            f"digest is {result.reduction:.0%} smaller",
                        )
                    )
        out.append(session.with_texts(texts))
    return out, sites


_FILLER: Final = re.compile(
    r"(?:^|(?<=[.!?]\s))(?:"
    r"(?:great|good|excellent) (?:question|point|idea)|absolutely|certainly|of course|sure thing|you're (?:absolutely )?right"
    r"|i(?:'d| would) be happy to|i hope this helps|let me know if|feel free to|as (?:i |we )?(?:mentioned|discussed|noted) (?:above|earlier|before)"
    r"|thank(?:s| you) (?:so much |very much )?for|just (?:checking in|circling back|wanted to)"
    r")\b[^.!?\n]*[.!?]+[ ]*",
    re.IGNORECASE | re.MULTILINE,
)


def fix_filler(sessions: Sequence[Session], pricing: Pricing) -> tuple[list[Session], list[Site]]:
    """Cut stock courtesies from bot-to-bot and bot output. The list is short on purpose.

    Sokolov (2026) found prose the hardest thing to compress without losing facts, so nothing
    here paraphrases. It only removes sentences that open with a phrase that carries none.
    """
    out, sites = [], []
    for session in sessions:
        texts: dict[int, str] = {}
        for index, event in enumerate(session.events):
            if event.kind in ("assistant", "relay"):
                fixed = _FILLER.sub("", event.text)
                if fixed.strip() and fixed != event.text:
                    texts[index] = fixed
                    sites.append(
                        Site(
                            session.id,
                            session.agent,
                            event.origin,
                            index,
                            pricing.count(event.text) - pricing.count(fixed),
                            "stock phrases",
                        )
                    )
        out.append(session.with_texts(texts))
    return out, sites


@dataclass(frozen=True, slots=True)
class WasteClass:
    key: str
    title: str
    action: str
    basis: str
    fix: Fix


# Order matters. Digest a log before asking whether to broadcast it, because a small digest that
# arrives is safer than a pointer someone may forget to open.
WASTE: Final[tuple[WasteClass, ...]] = (
    WasteClass(
        "empty-wakes",
        "Routine runs that found nothing",
        "Move the routine to an event trigger, or put a script check before the model.",
        "assumes the empty run can be avoided",
        fix_empty_wakes,
    ),
    WasteClass(
        "prefix-busts",
        "Volatile text above stable text",
        "Run `lint-cache --write` on the prompt so live values go last.",
        "exact text edit, re-priced",
        fix_prefix_busts,
    ),
    WasteClass(
        "raw-logs",
        "Undigested build and test logs",
        "Pipe logs through `distill-logs` before they enter context.",
        "exact text edit, audited, re-priced",
        fix_raw_logs,
    ),
    WasteClass(
        "duplicates",
        "Text the context already held",
        "Re-read changed ranges only. Refer to the earlier copy.",
        "exact text edit, re-priced",
        fix_duplicates,
    ),
    WasteClass(
        "relay-bloat",
        "One body pasted to several bots",
        "Send a `handoff` delta with a cargo pointer.",
        "includes expected cost of opening pointers",
        fix_relays,
    ),
    WasteClass(
        "filler",
        "Stock courtesies between bots",
        "Ask bots to report results only.",
        "phrase list, conservative",
        fix_filler,
    ),
)


# --- report ------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Saving:
    waste: WasteClass
    dollars: float
    sites: list[Site]


@dataclass(frozen=True, slots=True)
class Passenger:
    """Content found in more than one bot's context."""

    sha: str
    tokens: int
    bots: tuple[str, ...]
    copies: int
    origin: str


@dataclass(frozen=True, slots=True)
class Ballast:
    """A large tool result that nothing later referred to. Advice only, known in hindsight."""

    site: Site
    calls_left: int
    calls_needed: float


@dataclass(frozen=True, slots=True)
class Profile:
    before: Bill
    after: Bill
    after_dollars: float  # includes the expected cost of opening pointers
    savings: list[Saving]
    passengers: list[Passenger]
    ballast: list[Ballast]
    fixed: list[Session]
    counter: str
    replay_error: float | None

    @property
    def saved(self) -> float:
        return self.before.dollars - self.after_dollars

    @property
    def reduction(self) -> float:
        return self.saved / self.before.dollars if self.before.dollars else 0.0


def _passengers(sessions: Sequence[Session], count: TokenCounter) -> list[Passenger]:
    found: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for session in sessions:
        for event in session.events:
            if event.kind in ("tool", "relay", "user") and (size := count(event.text)) >= 4 * _MIN_TOKENS:
                found[_sha(event.text)].append((session.agent, event.origin, size))
    result = [
        Passenger(
            sha,
            rows[0][2],
            tuple(sorted({agent for agent, _, _ in rows})),
            len(rows),
            next((o for _, o, _ in rows if o.startswith("tool:")), rows[0][1]),
        )
        for sha, rows in found.items()
        if len({agent for agent, _, _ in rows}) > 1
    ]
    return sorted(result, key=lambda p: -p.tokens * p.copies)


def _ballast(sessions: Sequence[Session], pricing: Pricing) -> list[Ballast]:
    """Find results never mentioned again, and price removing them against the cache rebuild."""
    found = []
    for session in sessions:
        words = [set(re.findall(r"[A-Za-z_][\w./-]{5,}", e.text)) for e in session.events]
        sizes = [pricing.count(e.text) for e in session.events]
        calls = [i for i, e in enumerate(session.events) if e.kind == "assistant"]
        # Where the agent last used each word. One pass here saves comparing every pair of events.
        last_used = {word: i for i in calls for word in words[i]}
        earlier: set[str] = set()
        for index, event in enumerate(session.events):
            # Words already present before this result say nothing about whether it was used.
            introduced = words[index] - earlier
            earlier |= introduced
            if event.kind != "tool" or sizes[index] < 400:
                continue
            following = calls[bisect_right(calls, index) :]
            if len(following) < 3 or any(last_used.get(word, -1) > index for word in introduced):
                continue
            # The first call after it arrives had to read it. Removal could happen after that.
            needed = eviction_calls(sizes[index], 30, sum(sizes[index + 1 : following[1]]), prices=pricing.prices)
            site = Site(session.id, session.agent, event.origin, index, sizes[index], "never referred to again")
            found.append(Ballast(site, len(following) - 1, needed))
    return sorted(found, key=lambda b: -b.site.tokens * b.calls_left)


def profile(
    sessions: Sequence[Session],
    count: TokenCounter,
    *,
    prices: Prices = GROK_4_7,
    ttl: float | None = 300.0,
    half_life: float | None = None,
    open_probability: float = 0.5,
) -> Profile:
    """Price the team as it ran, then again after each fix in turn."""
    pricing = Pricing(prices, count, ttl, half_life)
    before = replay(sessions, pricing)
    current, bill, reopen, savings = list(sessions), before, 0.0, []
    for waste in WASTE:
        if waste.fix is fix_relays:
            edited, sites = fix_relays(current, pricing, open_probability)
            extra = _reopen_cost(current, edited, pricing, open_probability)
        else:
            (edited, sites), extra = waste.fix(current, pricing), 0.0
        if not sites:
            continue
        candidate = replay(edited, pricing)
        gain = bill.dollars - candidate.dollars - extra
        if gain <= 0:
            continue  # true, but not worth doing here
        savings.append(Saving(waste, gain, sites))
        current, bill, reopen = edited, candidate, reopen + extra
    billed = [e for s in sessions for e in s.events if e.billed_input is not None]
    error = (
        before.input_tokens / sum(e.billed_input or 0 for e in billed) - 1
        if billed and len(billed) == before.calls
        else None
    )
    return Profile(
        before,
        bill,
        bill.dollars + reopen,
        sorted(savings, key=lambda s: -s.dollars),
        _passengers(sessions, count),
        _ballast(current, pricing),
        current,
        count.name,
        error,
    )


def summary(result: Profile) -> dict[str, Any]:
    """The profile as plain data. Save it, and pass it back later as the baseline."""
    b = result.before
    return {
        "before": {
            "dollars": b.dollars,
            "calls": b.calls,
            "cached": b.cached,
            "fresh": b.fresh,
            "output": b.output,
            "cliff_calls": b.cliff_calls,
        },
        "after_dollars": result.after_dollars,
        "reduction": result.reduction,
        "fixes": [{"key": s.waste.key, "dollars": s.dollars, "places": len(s.sites)} for s in result.savings],
        "origins": [{"who": who, "dollars": dollars, "share": share} for who, dollars, share in charges_by_origin(b)],
        "counter": result.counter,
    }


def progress(old: Mapping[str, Any], new: Mapping[str, Any]) -> str:
    """Did the approved fixes work? Compare each kind of waste as a share of its own period.

    Shares, because a busy week costs more than a quiet one whatever the habits. They still move
    when the mix of work changes, so this shows whether a kind of waste fell. It does not prove
    that the fix was the cause.
    """
    try:
        if old["counter"] != new["counter"]:
            raise ValueError(f"the baseline was counted with {old['counter']}, this profile with {new['counter']}")
        rows = ["Since the baseline, as a share of each period's cost:"]
        shares = [{f["key"]: f["dollars"] / (p["before"]["dollars"] or 1.0) for f in p["fixes"]} for p in (old, new)]
        for waste in WASTE:
            before, after = (share.get(waste.key, 0.0) for share in shares)
            if before or after:
                verdict = "gone" if not after else "down" if after < before else "up" if after > before else "unchanged"
                rows.append(f"  {waste.key}: {before:.1%} to {after:.1%}, {verdict}")
        per_call = [p["before"]["dollars"] / (p["before"]["calls"] or 1) for p in (old, new)]
    except (KeyError, TypeError) as error:
        raise ValueError(f"not a saved profile: {error}") from error
    rows.append(f"  cost per call: ${per_call[0]:.5f} to ${per_call[1]:.5f}")
    return "\n".join(rows) + "\n"


def report(result: Profile, sessions: Sequence[Session], *, top: int = 5, min_saving: float = 0.05) -> str:
    """A short plan. No transcript text appears in it, so it is safe to paste."""
    b = result.before
    rows = [
        f"{len(sessions)} sessions, {len({s.agent for s in sessions})} bots, {b.calls} model calls, "
        f"{b.input_tokens:,.0f} input tokens re-read ({b.cache_hit_rate:.0%} from cache), ${b.dollars:.4f} at list prices.",
    ]
    if result.reduction < min_saving:
        # An audit is itself a passenger. If it found little, it should be short.
        return rows[0] + f" Found {result.reduction:.1%} waste, below the {min_saving:.0%} bar. Nothing to do.\n"
    rows += [
        f"With every fix below: ${result.after_dollars:.4f} ({result.reduction:.1%} less).",
        "",
        "Fixes, largest first. Each figure is what the fix added when applied in this order: "
        + ", ".join(w.key for w in WASTE)
        + ".",
    ]
    for number, saving in enumerate(result.savings, 1):
        rows.append(
            f"{number}. {saving.waste.title}: ${saving.dollars:.4f} ({saving.dollars / b.dollars:.1%}), {len(saving.sites)} places. {saving.waste.action}"
        )
        rows.append(f"   basis: {saving.waste.basis}")
        by_origin: dict[tuple[str, str], list[Site]] = defaultdict(list)
        for site in saving.sites:
            by_origin[site.agent, site.origin].append(site)
        for (agent, origin), group in sorted(by_origin.items(), key=lambda kv: -sum(s.tokens for s in kv[1]))[:3]:
            rows.append(
                f"   {agent} <- {origin}: {sum(s.tokens for s in group):,} tokens in {len(group)} places ({group[0].note}), e.g. {group[0].session}#{group[0].event}"
            )
    rows += ["", "Who put the cost on board:"]
    rows += [f"  {share:5.1%}  ${dollars:.4f}  {who}" for who, dollars, share in charges_by_origin(b)[:top]]
    if result.passengers:
        rows += ["", "Same content in several bots' contexts:"]
        rows += [
            f"  {p.sha} from {p.origin}: {p.tokens:,} tokens x{p.copies} in {', '.join(p.bots)}"
            for p in result.passengers[:top]
        ]
    if result.ballast:
        rows += ["", "Read once, then carried (hindsight, not in the total):"]
        for item in result.ballast[:top]:
            worth = (
                "removing it would have paid"
                if item.calls_left > item.calls_needed
                else "keep it, the cache rebuild costs more"
            )
            rows.append(
                f"  {item.site.session}#{item.site.event} {item.site.origin}: {item.site.tokens:,} tokens for {item.calls_left} more calls, break-even {item.calls_needed:.1f}: {worth}"
            )
    if b.cliff_calls:
        rows += [
            "",
            f"{b.cliff_calls} calls crossed the long-context price tier; {result.after.cliff_calls} would after the fixes.",
        ]
    rows += [
        "",
        f"Counted with {result.counter}. Assumes the bots behave the same after the fixes; confirm with billed usage.",
    ]
    if result.replay_error is not None:
        rows.append(f"Replayed input differs from billed input by {result.replay_error:+.1%}.")
    return "\n".join(rows) + "\n"
