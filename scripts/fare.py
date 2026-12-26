"""The fare model: what a token costs over its whole trip, not at the door.

An agent loop re-sends its context on every model call. A token admitted once is
therefore paid for on every later call until the session ends. Everything in this
project follows from pricing that trip.

Symbols
    m, h, o   price of an uncached input, cached input, and output token
    rho       h / m, the cache discount (0.25 at the default prices)
    q         probability that the cached prefix survives to the next call
    N         model calls that will read the token, counting the first

Expected price of carrying one token through one more call, in units of m:

    kappa(q) = q * rho + (1 - q)                                        (1)

A token's fare is one uncached read plus N - 1 carried reads:

    F(N, q) = 1 + (N - 1) * kappa(q)                                    (2)

With rho = 0.25 and a perfect cache, a token that rides 40 calls costs 10.75 times
its sticker price. With a cache that never survives it costs 40 times. That gap is
why q is a first-class variable here and not a footnote.

Prior work this builds on, with links in ARCHITECTURE.md:
    * Lumer et al. 2026 measured what volatile content does to agent caching.
    * Yang et al. 2026 showed that removing context can raise cost under caching.
    * Jia et al. 2026 (LazySweep) solved when to sweep dead context. ``eviction_calls``
      is the static form of the same trade and is not claimed as new.
    * Khailo 2026 priced idle gaps against cache lifetime.
    * Hamri and Talgam-Cohen 2026 (ZEBRA) framed agent budgets as a continuous
      knapsack solved on its Lagrange multiplier, as ``allocate_budget`` does.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final
from collections.abc import Iterable, Sequence


@dataclass(frozen=True, slots=True)
class Prices:
    """US dollars per million tokens.

    Defaults are the grok-4.7 list prices at docs.grok.com/developers/pricing, read on
    2026-12-26. That page also says a request whose prompt reaches the threshold is
    billed at the higher rate for *all* its tokens, so the tier is a cliff, not a slope.
    For a provider that charges extra to write the cache, set ``miss`` to the write price.
    """

    miss: float = 2.00
    hit: float = 0.50
    output: float = 6.00
    tier_threshold: int = 200_000
    tier_multiplier: float = 2.0

    def __post_init__(self) -> None:
        if not 0 < self.hit <= self.miss:
            raise ValueError("need 0 < hit <= miss")
        if self.output < 0 or self.tier_threshold <= 0 or self.tier_multiplier < 1:
            raise ValueError("invalid output price or tier")

    @property
    def rho(self) -> float:
        return self.hit / self.miss

    def call_cost(self, cached: float, fresh: float, output: float) -> float:
        """Dollars for one model call, including the long-context cliff."""
        tier = self.tier_multiplier if cached + fresh >= self.tier_threshold else 1.0
        return tier * (cached * self.hit + fresh * self.miss + output * self.output) / 1e6


GROK_4_7: Final = Prices()


# --- one token, one trip -----------------------------------------------------------


def survival(gap_seconds: float, *, ttl: float | None = None, half_life: float | None = None) -> float:
    """Probability that a cached prefix outlives an idle gap.

    Providers behave in one of two ways. Some publish a time to live, which is a step.
    Others evict under memory pressure and publish nothing, for which a constant hazard,
    hence exponential decay, is the least-assuming model. With neither given the cache is
    treated as warm, so the caller must opt in to assuming loss.
    """
    if gap_seconds < 0:
        raise ValueError("gap must be non-negative")
    if ttl is not None and gap_seconds > ttl:
        return 0.0
    return 2.0 ** (-gap_seconds / half_life) if half_life else 1.0


def kappa(q: float, prices: Prices = GROK_4_7) -> float:
    """Equation 1: the multiplier on one carried read."""
    if not 0.0 <= q <= 1.0:
        raise ValueError("q is a probability")
    return q * prices.rho + (1.0 - q)


def fare(calls: float, q: float = 1.0, prices: Prices = GROK_4_7) -> float:
    """Equation 2: lifetime cost of one token, in uncached-token units."""
    return 0.0 if calls <= 0 else 1.0 + max(0.0, calls - 1) * kappa(q, prices)


# --- prefix layout -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Block:
    """A movable piece of a prompt that changes between calls with probability ``change``."""

    name: str
    tokens: int
    change: float = 0.0

    @property
    def boarding_index(self) -> float:
        """L * s / (1 - s), where s = 1 - change. Higher boards earlier."""
        stable = 1.0 - self.change
        return math.inf if self.change <= 0 else self.tokens * stable / self.change


def expected_cached_tokens(blocks: Sequence[Block]) -> float:
    """Expected tokens served from cache for this order.

    A prefix cache matches up to the first changed byte, so block i hits only when it and
    everything before it are unchanged: the sum over i of L_i * s_1 * ... * s_i.
    """
    alive, total = 1.0, 0.0
    for block in blocks:
        alive *= 1.0 - block.change
        total += alive * block.tokens
    return total


def boarding_order(blocks: Iterable[Block]) -> list[Block]:
    """The order that maximises expected cached tokens.

    Exchange argument. For neighbours a, b behind the same prefix, a-first is at least as
    good exactly when L_a*s_a + L_b*s_a*s_b >= L_b*s_b + L_a*s_a*s_b, which rearranges to
    L_a*s_a/(1-s_a) >= L_b*s_b/(1-s_b). The index depends on one block alone, so sorting by
    it is globally optimal. This is Smith's 1956 ratio rule on a multiplicative chain. The
    tests check it against every permutation. It assumes blocks change independently.

    ``sorted`` is stable, so blocks that never change keep the author's order.
    """
    return sorted(blocks, key=lambda b: -b.boarding_index)


# --- decisions -------------------------------------------------------------------------


def eviction_calls(removed: int, digest: int, suffix: int, q: float = 1.0, prices: Prices = GROK_4_7) -> float:
    """Calls that must remain before removing mid-context tokens pays for itself.

    Replacing R tokens with a d-token digest forces the suffix S to be read uncached once.
    Keeping costs kappa*(R+S) a call. Removing costs (d+S) once, then kappa*(d+S) a call:

        N* = (1 - kappa) * (d + S) / (kappa * (R - d))                   (3)

    A cold cache gives kappa = 1 and N* = 0, so housekeeping is free right after an expiry.
    """
    if min(removed, digest, suffix) < 0:
        raise ValueError("token counts must be non-negative")
    if digest >= removed:
        return math.inf
    k = kappa(q, prices)
    return (1.0 - k) * (digest + suffix) / (k * (removed - digest))


@dataclass(frozen=True, slots=True)
class Receiver:
    """A teammate about to be sent something."""

    name: str
    calls: int  # model calls it will make after receipt, counting the first
    context: int = 20_000  # tokens it re-reads on the extra call that opens a pointer
    open_probability: float = 0.5  # chance it needs the body at all


@dataclass(frozen=True, slots=True)
class ShipOrPoint:
    receiver: str
    ship: float
    point: float
    threshold: float  # open probability below which the pointer is cheaper

    @property
    def verdict(self) -> str:
        return "point" if self.point < self.ship else "ship"


def ship_or_point(
    body: int,
    receiver: Receiver,
    *,
    pointer: int = 40,
    opened_fraction: float = 1.0,
    open_output: int = 60,
    q: float = 1.0,
    prices: Prices = GROK_4_7,
) -> ShipOrPoint:
    """Inline a body in a handoff, or send a hash pointer the receiver may open?

        ship  = b * F(N)
        point = r * F(N) + p * (f*b*F(N) + open_output*o/m + kappa*C)     (4)

    The bracket is the price of being wrong: the part opened, the tokens that ask for it, and
    one extra call that re-reads the receiver's context C. Setting the sides equal gives a
    threshold on p. Because the threshold needs no guess about p, reports show it. Subtree
    hashes let a receiver open one branch, so f can be far below 1.
    """
    if body < 0 or pointer < 0 or not 0 < opened_fraction <= 1:
        raise ValueError("invalid body, pointer, or opened_fraction")
    if not 0 <= receiver.open_probability <= 1:
        raise ValueError("open_probability is a probability")
    trip = fare(receiver.calls, q, prices)
    ship = body * trip
    miss_penalty = (
        opened_fraction * body * trip + open_output * prices.output / prices.miss + kappa(q, prices) * receiver.context
    )
    threshold = (body - pointer) * trip / miss_penalty if miss_penalty else 0.0
    return ShipOrPoint(
        receiver.name,
        ship,
        pointer * trip + receiver.open_probability * miss_penalty,
        min(1.0, max(0.0, threshold)),
    )


@dataclass(frozen=True, slots=True)
class PinOrDefer:
    pin: float
    defer: float
    threshold: float  # chance of use per session below which deferring is cheaper

    @property
    def verdict(self) -> str:
        return "defer" if self.defer < self.pin else "pin"


def pin_or_defer(
    schema: int,
    *,
    stub: int,
    calls: float,
    context: float,
    use_probability: float,
    rides: float | None = None,
    lookup_output: int = 40,
    q: float = 1.0,
    prices: Prices = GROK_4_7,
) -> PinOrDefer:
    """Keep a tool definition in every prompt, or load it when it is needed?

    A definition sits in the stable prefix, so its first read is usually cached as well:

        pin   = t * N * kappa
        defer = r * N * kappa + p * (t*F(L) + lookup_output*o/m + kappa*C)     (6)

    Here t is the definition, r the one-line stub left in its place, C the context re-read by
    the extra call that looks it up, p the chance a session needs it, and L (``rides``) the calls
    left once it is loaded. With nothing known about L, a need arises halfway through on average
    and L = (N+1)/2. A tool used first thing rides the whole session. The copy is appended, not inserted,
    which keeps the cache in front of it. This is the pointer trade of equation 4, applied to
    text the platform puts on board before anyone speaks.
    """
    if schema < 0 or stub < 0 or calls < 1 or context < 0:
        raise ValueError("sizes must be non-negative and a session needs at least one call")
    if not 0 <= use_probability <= 1:
        raise ValueError("use_probability is a probability")
    carried = calls * kappa(q, prices)
    penalty = (
        schema * fare((calls + 1) / 2 if rides is None else rides, q, prices)
        + lookup_output * prices.output / prices.miss
    )
    penalty += kappa(q, prices) * context
    return PinOrDefer(
        schema * carried,
        stub * carried + use_probability * penalty,
        min(1.0, max(0.0, (schema - stub) * carried / penalty)),
    )


@dataclass(frozen=True, slots=True)
class Delegation:
    inline: float
    delegated: float

    @property
    def saving(self) -> float:
        return self.inline - self.delegated

    @property
    def verdict(self) -> str:
        return "delegate" if self.saving > 0 else "inline"


def delegation(
    *,
    hub_context: int,
    hub_calls_after: int,
    work_calls: int,
    raw_output: int,
    bootstrap: int,
    report: int,
    worker_price: float = 1.0,
    q: float = 1.0,
    prices: Prices = GROK_4_7,
) -> Delegation:
    """Should the hub do the work, or spawn a worker and read its report?

    Inline, each of the n work calls re-reads the hub's context H, and the raw output T then
    rides the hub's remaining N calls. Delegated, the worker pays its bootstrap B, carries T
    only while it works, and the hub carries a report d. Output arrives evenly, so it waits
    (n - 1)/2 calls on average.

        inline    = n*kappa*H + T*(1 + kappa*((n-1)/2 + N))
        delegated = w*(B*F(n) + T*(1 + kappa*(n-1)/2) + d*o/m) + d*F(N)   (5)

    ``worker_price`` is w, the worker model's price relative to the hub's. Delegent (Gu and
    Lin 2026) is the case w << 1. This prices tokens only. Yuan et al. 2026 and Ruiz Luyten et al.
    2026 show that tightly coupled work can do worse when split, whatever it costs.
    """
    if min(hub_context, hub_calls_after, raw_output, bootstrap, report) < 0 or work_calls < 1:
        raise ValueError("counts must be non-negative and work_calls at least 1")
    k, half = kappa(q, prices), (work_calls - 1) / 2
    inline = work_calls * k * hub_context + raw_output * (1 + k * (half + hub_calls_after))
    worker = (
        bootstrap * fare(work_calls, q, prices) + raw_output * (1 + k * half) + report * prices.output / prices.miss
    )
    return Delegation(inline, worker_price * worker + report * fare(hub_calls_after, q, prices))


@dataclass(frozen=True, slots=True)
class Job:
    """Work competing for a shared budget, with value w * (1 - exp(-tokens / tau)).

    ``tau`` is the spend at which about 63% of the value has been bought. Diminishing returns
    are the assumption that matters; the exponential is a convenient one-parameter shape.
    """

    name: str
    weight: float
    tau: float


def allocate_budget(jobs: Sequence[Job], budget: float) -> dict[str, float]:
    """Split a budget so the last token everywhere buys the same value.

    The optimum satisfies w/tau * exp(-b/tau) = lam for every funded job, so
    b(lam) = tau * ln(w / (lam * tau)), floored at zero. Spend falls as lam rises, so
    bisection on ln(lam) finds the split. Jobs whose first token is worth less than lam get
    nothing. That is an answer, and it tells the Chief of Staff what not to start.
    """
    if not all(map(math.isfinite, [budget, *(x for j in jobs for x in (j.weight, j.tau))])):
        raise ValueError("budget, weights and taus must be finite numbers")
    if budget < 0 or any(j.weight <= 0 or j.tau <= 0 for j in jobs):
        raise ValueError("budget must be non-negative; weights and taus positive")
    if len({j.name for j in jobs}) != len(jobs):
        raise ValueError("job names must be unique")
    if not jobs or budget == 0:
        return {j.name: 0.0 for j in jobs}

    log_first = {j.name: math.log(j.weight / j.tau) for j in jobs}

    def spend(log_lam: float) -> dict[str, float]:
        return {j.name: max(0.0, j.tau * (log_first[j.name] - log_lam)) for j in jobs}

    high = max(log_first.values())  # nothing is worth buying here
    low = high - budget / min(j.tau for j in jobs) - 1.0  # certainly overspends here
    for _ in range(200):
        middle = (low + high) / 2
        if sum(spend(middle).values()) > budget:
            low = middle
        else:
            high = middle
    return spend(high)


# --- how often to wake ---------------------------------------------------------------------


def event_rate(runs: int, empty_runs: int, interval_hours: float) -> float:
    """Useful events per hour, estimated from how often a routine woke for nothing.

    If events arrive at random at rate r, a wake after T hours finds nothing with probability
    exp(-r*T). Half a run is added to each side so that "always busy" and "never busy" give
    large and small rates instead of infinity and zero.
    """
    if not 0 <= empty_runs <= runs or runs < 1 or interval_hours <= 0:
        raise ValueError("need 0 <= empty_runs <= runs, at least one run, and a positive interval")
    return -math.log((empty_runs + 0.5) / (runs + 1)) / interval_hours


def wake_interval(cost_per_run: float, events_per_hour: float, value_of_an_hour: float) -> float:
    """Hours between wakes that balance the price of waking against the price of being late.

        cost per hour = c/T + v*r*T/2,   lowest at   T* = sqrt(2c / (v*r))     (7)

    An event waits T/2 on average. This is Harris's 1913 order-quantity rule, with wakes in
    place of deliveries and lateness in place of storage.
    """
    if min(cost_per_run, events_per_hour, value_of_an_hour) <= 0:
        raise ValueError("cost, rate, and value must be positive")
    return math.sqrt(2 * cost_per_run / (value_of_an_hour * events_per_hour))


def implied_value_of_an_hour(cost_per_run: float, events_per_hour: float, interval_hours: float) -> float:
    """What the present schedule says an hour's earlier notice is worth. Equation 7, solved for v.

    Few people can say what an hour is worth. Most can say whether a figure is absurd.
    """
    if min(cost_per_run, events_per_hour, interval_hours) <= 0:
        raise ValueError("cost, rate, and interval must be positive")
    return 2 * cost_per_run / (events_per_hour * interval_hours**2)
