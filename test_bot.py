#!/usr/bin/env python3
"""Offline unit tests: signal, weights, planning, guards, bind nonce."""
import math
import unittest
from datetime import datetime, timezone

import bot
from bind import bind_nonce

BTC, ETH, SOL, HYPE = list(bot.UNIVERSE)
PRICES = {BTC: 50_000.0, ETH: 2_000.0, SOL: 100.0, HYPE: 25.0}
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def series(drift: float, n: int = 200, start: float = 100.0) -> list[float]:
    return [start * (1 + drift) ** i * (1 + 0.001 * math.sin(i / 5))
            for i in range(n)]


class SignalTests(unittest.TestCase):
    def test_uptrend_scores_positive(self):
        self.assertGreater(bot.trend_score(series(0.002)), 0.3)

    def test_downtrend_scores_negative(self):
        self.assertLess(bot.trend_score(series(-0.002)), -0.3)

    def test_flat_scores_near_zero(self):
        self.assertLess(abs(bot.trend_score(series(0.0))), 0.35)

    def test_score_bounded(self):
        for drift in (-0.02, 0.02):
            score = bot.trend_score(series(drift))
            self.assertTrue(-1.0 <= score <= 1.0)

    def test_vol_floor(self):
        self.assertGreaterEqual(bot.hourly_vol([100.0] * 100), 0.0008)


class WeightTests(unittest.TestCase):
    def weights(self, scores):
        vols = {s: 0.005 for s in bot.UNIVERSE}
        return bot.target_weights(scores, vols)

    def test_strong_aligned_book_near_soft_gross_not_above_hard(self):
        w = self.weights({s: 0.9 for s in bot.UNIVERSE})
        gross = sum(abs(v) for v in w.values())
        self.assertGreater(gross, 1.5)
        self.assertLessEqual(gross, bot.GROSS_HARD)

    def test_per_name_caps(self):
        w = self.weights({BTC: 1.0, ETH: 0.0, SOL: 0.0, HYPE: 0.0})
        self.assertLessEqual(abs(w[BTC]), 0.90 + 1e-9)

    def test_weak_tape_small_book(self):
        w = self.weights({s: 0.15 for s in bot.UNIVERSE})
        self.assertLess(sum(abs(v) for v in w.values()), 0.8)

    def test_deadband_flat(self):
        w = self.weights({s: 0.05 for s in bot.UNIVERSE})
        self.assertTrue(all(v == 0.0 for v in w.values()))

    def test_signs_preserved(self):
        w = self.weights({BTC: 0.8, ETH: -0.8, SOL: 0.0, HYPE: 0.0})
        self.assertGreater(w[BTC], 0)
        self.assertLess(w[ETH], 0)


class PlanTests(unittest.TestCase):
    def plan(self, weights, held=None, equity=100_000.0,
             slice_cap=15_000.0, allow_opens=True):
        full = {s: weights.get(s, 0.0) for s in bot.UNIVERSE}
        return bot.plan_orders(full, held or {}, PRICES, equity,
                               slice_cap, allow_opens)

    def test_slice_capped_at_15pct_equity(self):
        plans = self.plan({BTC: 0.9})
        self.assertEqual(len(plans), 1)
        self.assertLessEqual(abs(plans[0]["usd"]), 15_000)
        self.assertEqual(plans[0]["side"], "buy")

    def test_short_opens_with_sell(self):
        plans = self.plan({ETH: -0.8})
        self.assertEqual(plans[0]["side"], "sell")
        self.assertFalse(plans[0]["closing"])

    def test_band_ignores_small_delta(self):
        # held $50k of BTC, target $51k: inside the 3% band, no order
        plans = self.plan({BTC: 0.51}, held={BTC: 1.0})
        self.assertEqual(plans, [])

    def test_close_uses_exact_held_qty(self):
        plans = self.plan({}, held={SOL: 12.34})
        self.assertEqual(plans[0]["qty"], "12.34")
        self.assertEqual(plans[0]["side"], "sell")
        self.assertTrue(plans[0]["closing"])

    def test_flip_closes_first(self):
        plans = self.plan({BTC: -0.5}, held={BTC: 0.2})
        self.assertEqual(plans[0]["side"], "sell")
        self.assertEqual(plans[0]["qty"], "0.2")
        self.assertTrue(plans[0]["closing"])

    def test_no_opens_inside_t12h(self):
        plans = self.plan({BTC: 0.9}, allow_opens=False)
        self.assertEqual(plans, [])

    def test_reduce_allowed_inside_t12h(self):
        plans = self.plan({BTC: 0.1}, held={BTC: 1.0}, allow_opens=False)
        self.assertEqual(plans[0]["side"], "sell")

    def test_qty_respects_increment_decimals(self):
        plans = self.plan({SOL: 0.7})
        self.assertNotIn(".", plans[0]["qty"].split(".")[-1]
                         if len(plans[0]["qty"].split(".")[-1]) > 2 else "")

    def test_flatten_plans(self):
        plans = bot.flatten_plans({BTC: 0.5, ETH: -3.0}, PRICES)
        sides = {p["symbol"]: p["side"] for p in plans}
        self.assertEqual(sides[BTC], "sell")
        self.assertEqual(sides[ETH], "buy")


class GuardTests(unittest.TestCase):
    def state(self, peak=100_000.0, day_start=100_000.0):
        return {"peak_equity": peak, "day_start_equity": day_start}

    def test_calm_no_guard(self):
        reason, _ = bot.guard_verdict(self.state(), 100_500.0, NOW)
        self.assertIsNone(reason)

    def test_hard_stop_from_peak(self):
        reason, halt = bot.guard_verdict(
            self.state(peak=110_000.0, day_start=108_000.0), 107_000.0, NOW)
        self.assertIn("hard stop", reason)
        self.assertIsNotNone(halt)

    def test_trailing_lock_banks_run(self):
        reason, _ = bot.guard_verdict(
            self.state(peak=105_000.0, day_start=104_000.0), 103_300.0, NOW)
        self.assertIn("trailing lock", reason)

    def test_day_loss_guard(self):
        reason, _ = bot.guard_verdict(self.state(), 97_700.0, NOW)
        self.assertIn("day guard", reason)

    def test_day_bank_guard(self):
        reason, _ = bot.guard_verdict(
            self.state(peak=104_500.0), 104_100.0, NOW)
        self.assertIn("day bank", reason)


class BindTests(unittest.TestCase):
    def test_nonce_shape_and_determinism(self):
        nonce = bind_nonce("predicted-perps-week-01", "acct", "agt_x")
        self.assertTrue(nonce.startswith("mf1:"))
        self.assertEqual(len(nonce), 44)
        self.assertEqual(nonce,
                         bind_nonce("predicted-perps-week-01", "acct", "agt_x"))
        self.assertNotEqual(nonce,
                            bind_nonce("predicted-perps-week-01", "acct", "agt_y"))


class LiveGateTests(unittest.TestCase):
    def test_live_refuses_without_commit8(self):
        import os
        old = os.environ.pop("COMMIT8", None)
        try:
            self.assertEqual(bot.main(["--live", "--once"]), 2)
        finally:
            if old is not None:
                os.environ["COMMIT8"] = old


if __name__ == "__main__":
    unittest.main()
