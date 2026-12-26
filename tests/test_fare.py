"""The maths, checked against brute force and simulation instead of against itself."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "benchmarks")]

import itertools  # noqa: E402
import math  # noqa: E402
import random  # noqa: E402
import unittest  # noqa: E402

import fare  # noqa: E402
from fare import Block, Job, Prices, Receiver  # noqa: E402
from tokens import TokenCounter, estimate_tokens  # noqa: E402


class FareTests(unittest.TestCase):
    def test_fare_matches_a_call_by_call_sum(self) -> None:
        prices = Prices(miss=3.0, hit=0.3)
        for calls, q in itertools.product((1, 2, 7, 40), (0.0, 0.35, 1.0)):
            total = 1.0
            for _ in range(calls - 1):
                total += (q * prices.hit + (1 - q) * prices.miss) / prices.miss
            self.assertAlmostEqual(fare.fare(calls, q, prices), total)

    def test_no_calls_means_no_fare(self) -> None:
        self.assertEqual(fare.fare(0), 0.0)

    def test_survival_is_a_step_or_a_decay(self) -> None:
        self.assertEqual(fare.survival(299, ttl=300), 1.0)
        self.assertEqual(fare.survival(301, ttl=300), 0.0)
        self.assertAlmostEqual(fare.survival(120, half_life=60), 0.25)
        with self.assertRaises(ValueError):
            fare.survival(-1)

    def test_the_price_tier_is_a_cliff(self) -> None:
        prices = Prices()
        below, at = prices.call_cost(0, 199_999, 0), prices.call_cost(0, 200_000, 0)
        self.assertAlmostEqual(at / below, 2.0, places=4)

    def test_invalid_prices_are_rejected(self) -> None:
        for bad in ({"hit": 0}, {"hit": 5, "miss": 1}, {"tier_multiplier": 0.5}):
            with self.assertRaises(ValueError):
                Prices(**bad)


class LayoutTests(unittest.TestCase):
    def test_expected_cached_tokens_matches_simulation(self) -> None:
        rng = random.Random(1)
        blocks = [Block("a", 300, 0.1), Block("b", 50, 0.6), Block("c", 700, 0.3)]
        trials, seen = 40_000, 0
        for _ in range(trials):
            for block in blocks:
                if rng.random() < block.change:
                    break
                seen += block.tokens
        self.assertAlmostEqual(fare.expected_cached_tokens(blocks), seen / trials, delta=5)

    def test_boarding_order_beats_every_permutation(self) -> None:
        rng = random.Random(2)
        for _ in range(60):
            blocks = [Block(str(i), rng.randint(1, 900), rng.choice([0, 0.01, 0.2, 0.5, 0.9, 1.0])) for i in range(6)]
            best = max(map(fare.expected_cached_tokens, itertools.permutations(blocks)))
            self.assertAlmostEqual(fare.expected_cached_tokens(fare.boarding_order(blocks)), best, places=6)

    def test_stable_blocks_keep_their_order(self) -> None:
        blocks = [Block("small", 1), Block("clock", 5, 1.0), Block("large", 900)]
        self.assertEqual([b.name for b in fare.boarding_order(blocks)], ["small", "large", "clock"])


class DecisionTests(unittest.TestCase):
    def test_eviction_break_even_is_where_the_two_bills_cross(self) -> None:
        removed, digest, suffix, q, prices = 5000, 200, 30_000, 0.8, Prices()
        k = fare.kappa(q, prices)
        keep = lambda n: n * k * (removed + suffix)  # noqa: E731
        drop = lambda n: (digest + suffix) + (n - 1) * k * (digest + suffix)  # noqa: E731
        needed = fare.eviction_calls(removed, digest, suffix, q, prices)
        self.assertAlmostEqual(keep(needed), drop(needed), places=6)
        self.assertLess(keep(math.floor(needed)), drop(math.floor(needed)))
        self.assertGreater(keep(math.ceil(needed) + 1), drop(math.ceil(needed) + 1))

    def test_a_cold_cache_makes_housekeeping_free(self) -> None:
        self.assertEqual(fare.eviction_calls(1000, 10, 50_000, q=0.0), 0.0)

    def test_a_digest_that_is_not_smaller_never_pays(self) -> None:
        self.assertEqual(fare.eviction_calls(100, 100, 10), math.inf)

    def test_ship_or_point_threshold_is_the_indifference_point(self) -> None:
        first = fare.ship_or_point(3000, Receiver("r", 12, 8000))
        self.assertTrue(0 < first.threshold < 1)
        at = fare.ship_or_point(3000, Receiver("r", 12, 8000, first.threshold))
        self.assertAlmostEqual(at.ship, at.point, places=6)
        self.assertEqual(fare.ship_or_point(3000, Receiver("r", 12, 8000, first.threshold - 0.01)).verdict, "point")
        self.assertEqual(fare.ship_or_point(3000, Receiver("r", 12, 8000, first.threshold + 0.01)).verdict, "ship")

    def test_small_bodies_ship(self) -> None:
        self.assertEqual(fare.ship_or_point(30, Receiver("r", 12)).verdict, "ship")

    def test_delegation_matches_a_step_by_step_bill(self) -> None:
        h, after, n, raw, boot, d = 50_000, 10, 5, 20_000, 6000, 300
        k, w, prices = fare.GROK_4_7.rho, 0.5, fare.GROK_4_7
        piece, inline, worker = raw / n, 0.0, 0.0
        for call in range(n):
            inline += k * h + piece * call * k + piece
            worker += boot * (1 if call == 0 else k) + piece * call * k + piece
        inline += after * k * raw
        worker += d * prices.output / prices.miss
        got = fare.delegation(
            hub_context=h, hub_calls_after=after, work_calls=n, raw_output=raw, bootstrap=boot, report=d, worker_price=w
        )
        self.assertAlmostEqual(got.inline, inline, places=6)
        self.assertAlmostEqual(got.delegated, w * worker + d * (1 + (after - 1) * k), places=6)

    def test_budget_beats_random_splits_and_is_spent(self) -> None:
        rng = random.Random(4)
        jobs = [Job("engine", 5, 8000), Job("audio", 1, 2000), Job("ui", 2, 5000), Job("polish", 0.02, 9000)]
        value = lambda split: sum(j.weight * (1 - math.exp(-split[j.name] / j.tau)) for j in jobs)  # noqa: E731
        best = fare.allocate_budget(jobs, 12_000)
        self.assertAlmostEqual(sum(best.values()), 12_000, places=3)
        for _ in range(3000):
            cuts = [rng.random() for _ in jobs]
            split = {j.name: 12_000 * c / sum(cuts) for j, c in zip(jobs, cuts, strict=True)}
            self.assertLessEqual(value(split), value(best) + 1e-9)

    def test_budget_names_what_not_to_start(self) -> None:
        self.assertEqual(fare.allocate_budget([Job("fix", 10, 5000), Job("polish", 0.001, 5000)], 4000)["polish"], 0.0)

    def test_budget_edge_cases(self) -> None:
        self.assertEqual(fare.allocate_budget([], 10), {})
        self.assertEqual(fare.allocate_budget([Job("a", 1, 1)], 0), {"a": 0.0})
        with self.assertRaises(ValueError):
            fare.allocate_budget([Job("a", 1, 1), Job("a", 2, 1)], 5)

    def test_a_budget_must_be_a_real_number(self) -> None:
        for bad in (math.nan, math.inf, -math.inf):
            for jobs, budget in (([Job("a", 1, 1)], bad), ([Job("a", bad, 1)], 5), ([Job("a", 1, bad)], 5), ([], bad)):
                with self.assertRaises(ValueError):
                    fare.allocate_budget(jobs, budget)


class TokenTests(unittest.TestCase):
    def test_estimator_is_deterministic_and_total(self) -> None:
        for text in ("", " ", "\0", "\ud800", "漢字かな", "a" * 10_000, "🎮" * 50, "\t\t}\r\n"):
            self.assertEqual(estimate_tokens(text), estimate_tokens(text))
            self.assertGreaterEqual(estimate_tokens(text), 0)

    def test_counter_reports_how_it_counted(self) -> None:
        self.assertEqual(TokenCounter("estimate").name, "estimate")
        self.assertEqual(TokenCounter("estimate")(""), 0)

    def test_estimator_tracks_the_real_tokenizer(self) -> None:
        try:
            exact = TokenCounter("tiktoken")
        except RuntimeError:
            self.skipTest("tiktoken is not installed")
        import fixtures

        for text in (
            fixtures.game_log().text,
            fixtures.routine_prompt(3),
            Path(fare.__file__).read_text(encoding="utf-8"),
        ):
            self.assertLess(abs(estimate_tokens(text) / exact(text) - 1), 0.15)


if __name__ == "__main__":
    unittest.main()
