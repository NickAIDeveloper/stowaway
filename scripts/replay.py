"""Price every model call in a team's transcripts, and charge each token to whoever sent it.

Most profilers count tokens where they are read. In a team that points at the wrong bot. If a
build bot pastes a 9,000-token log to three teammates, the three teammates look expensive and
the build bot looks cheap. Here each token is charged to its *origin*, for its whole trip
through every session it entered. The fix belongs at the origin.

Lee (2026) studied who pays when organisations exchange compressed messages. Chen and Shi (2026)
split one agent's bill by the kind of compression applied. This asks which teammate to talk to.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from cache_linter import common_prefix
from fare import Prices, survival
from tokens import TokenCounter
from transcripts import Session


@dataclass(slots=True)
class Bill:
    dollars: float = 0.0
    calls: int = 0
    cached: float = 0.0
    fresh: float = 0.0
    output: int = 0
    cliff_calls: int = 0
    by_origin: dict[tuple[str, str], float] = field(default_factory=lambda: defaultdict(float))

    @property
    def input_tokens(self) -> float:
        return self.cached + self.fresh

    @property
    def cache_hit_rate(self) -> float:
        return self.cached / self.input_tokens if self.input_tokens else 0.0


@dataclass(frozen=True, slots=True)
class Pricing:
    prices: Prices
    count: TokenCounter
    ttl: float | None = 300.0
    half_life: float | None = None

    def survives(self, gap: float) -> float:
        return survival(max(0.0, gap), ttl=self.ttl, half_life=self.half_life)


class _Prompt:
    """The prompt as it grows, with running totals so that a call need not re-add every block.

    A session of n events makes about n/2 calls, and each one re-sends everything before it. Adding
    up the blocks on each call is quadratic, and long sessions are the ones worth auditing.
    """

    def __init__(self) -> None:
        self.blocks: list[tuple[str, int]] = []  # (origin, tokens) in prompt order
        self.total = 0
        self.per_origin: dict[str, int] = defaultdict(int)

    def add(self, origin: str, tokens: int) -> None:
        self.blocks.append((origin, tokens))
        self.total += tokens
        self.per_origin[origin] += tokens

    def resize(self, index: int, tokens: int) -> None:
        origin, old = self.blocks[index]
        self.blocks[index] = (origin, tokens)
        self.total += tokens - old
        self.per_origin[origin] += tokens - old

    def fresh_by_origin(self, cached: float) -> dict[str, float]:
        """Uncached tokens per origin. The cache holds a prefix, so walk back from the end."""
        fresh: dict[str, float] = defaultdict(float)
        end = float(self.total)
        for origin, tokens in reversed(self.blocks):
            if end <= cached:
                break
            fresh[origin] += min(float(tokens), end - cached)
            end -= tokens
        return fresh


def _opening(session: Session) -> str:
    """Everything sent on the first call."""
    parts = []
    for event in session.events:
        if event.kind == "assistant":
            break
        parts.append(event.text)
    return "\n".join(parts)


def replay(sessions: Sequence[Session], pricing: Pricing) -> Bill:
    """Price every call in order, with the cache state each one would have met."""
    bill = Bill()
    previous: dict[str, tuple[str, float | None]] = {}  # agent -> last opening and its time
    for session in sessions:
        opening = _opening(session)
        warm = 0.0
        if session.agent in previous:
            old, ended = previous[session.agent]
            # With no clocks we cannot say the cache is warm between sessions, so assume cold.
            if ended is not None and session.start != float("inf"):
                shared = pricing.count(opening[: common_prefix(old, opening)])
                warm = pricing.survives(session.start - ended) * shared
        previous[session.agent] = (opening, _replay_session(session, pricing, bill, warm))
    return bill


def _replay_session(session: Session, pricing: Pricing, bill: Bill, warm: float) -> float | None:
    """Add one session to the bill. ``warm`` is how many leading tokens the cache already holds."""
    count, prices = pricing.count, pricing.prices
    prompt = _Prompt()
    system: tuple[int, str] | None = None  # where the system prompt sits, and its text
    last_call: float | None = None

    for event in session.events:
        size = count(event.text)
        if event.kind == "system" and system is not None:
            index, text = system
            if text != event.text:
                # A rewritten system prompt keeps only its shared start, and every later token
                # sits behind the change. One edit re-reads the conversation.
                warm = min(warm, count(event.text[: common_prefix(text, event.text)]))
                prompt.resize(index, size)
                system = (index, event.text)
            continue
        if event.kind != "assistant":
            if event.kind == "system":
                system = (len(prompt.blocks), event.text)
            prompt.add(event.origin, size)
            continue

        if last_call is not None and event.ts is not None:
            warm *= pricing.survives(event.ts - last_call)
        cached = min(warm, float(prompt.total))
        fresh = prompt.total - cached
        over_cliff = prompt.total >= prices.tier_threshold
        tier = prices.tier_multiplier if over_cliff else 1.0

        bill.calls += 1
        bill.dollars += prices.call_cost(cached, fresh, size)
        bill.cached += cached
        bill.fresh += fresh
        bill.output += size
        bill.cliff_calls += over_cliff

        # Charge every block the cached price, then add the difference for the uncached tail.
        for origin, tokens in prompt.per_origin.items():
            bill.by_origin[session.agent, origin] += tier * tokens * prices.hit / 1e6
        for origin, extra in prompt.fresh_by_origin(cached).items():
            bill.by_origin[session.agent, origin] += tier * extra * (prices.miss - prices.hit) / 1e6
        bill.by_origin[session.agent, "assistant"] += tier * size * prices.output / 1e6

        prompt.add("assistant", size)
        # The Grok API docs show the previous reply served from cache on the next request, so
        # output counts as warm. A provider that caches only what it read would cost a bit more.
        warm = float(prompt.total)
        last_call = event.ts if event.ts is not None else last_call
    return last_call


def charges_by_origin(bill: Bill) -> list[tuple[str, float, float]]:
    """(who boarded it, dollars, share), largest first. Relays are charged to their sender."""
    totals: dict[str, float] = defaultdict(float)
    for (agent, origin), dollars in bill.by_origin.items():
        if origin.startswith("bot:"):
            totals[f"{origin[4:]} (messages to teammates)"] += dollars
        else:
            totals[f"{agent} ({'own output' if origin == 'assistant' else origin})"] += dollars
    grand = sum(totals.values()) or 1.0
    return sorted(((who, d, d / grand) for who, d in totals.items()), key=lambda row: (-row[1], row[0]))
