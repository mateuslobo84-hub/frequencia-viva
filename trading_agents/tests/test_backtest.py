import unittest

from trading_agents.backtest import (Costs, ExitRule, Signal, analyst_confidence, dedupe,
                                     exit_on_candle, find_signals, simulate_trade)


def flat(n, px=100.0, vol=1000.0, t0=0):
    return [(t0 + k * 300_000, px, px, px, px, vol) for k in range(n)]


class BacktestTests(unittest.TestCase):
    def test_confidence_matches_analyst_rules(self):
        self.assertEqual(analyst_confidence(3.0, 0.5), 0.65)   # 0.30 + 0.20 + 0.15
        self.assertEqual(analyst_confidence(3.0, 0.1), 0.50)   # sem preço alinhado
        self.assertEqual(analyst_confidence(10.0, 1.0), 0.70)  # volume limitado a +0.25

    def test_volume_spike_detected_only_when_price_rises(self):
        c = flat(320)
        for k in range(300, 312):  # última hora com 5x volume e preço subindo
            t, *_ = c[k]
            px = 100 + (k - 299) * 0.1
            c[k] = (t, px, px, px, px, 5000.0)
        sigs = find_signals("X", c, 3.0, 0.6)
        self.assertTrue(sigs)
        self.assertGreaterEqual(sigs[0].ratio, 3.0)
        c_down = list(c)
        for k in range(300, 312):  # mesmo volume, preço caindo
            t, *_ = c[k]
            px = 100 - (k - 299) * 0.1
            c_down[k] = (t, px, px, px, px, 5000.0)
        self.assertFalse(find_signals("X", c_down[:313], 3.0, 0.6))

    def test_stop_checked_before_target_and_gap_fills_worse(self):
        rule = ExitRule("t", 3.0, target_pct=6.0)
        # vela toca stop e alvo: assume stop (conservador)
        self.assertEqual(exit_on_candle(rule, (0, 100, 107, 96, 100, 1), 100, 97, 1), 97)
        # abriu abaixo do stop: sai na abertura
        self.assertEqual(exit_on_candle(rule, (0, 95, 96, 94, 95, 1), 100, 97, 1), 95)
        self.assertEqual(exit_on_candle(rule, (0, 100, 106.5, 99, 100, 1), 100, 97, 1), 106)

    def test_trade_return_includes_fees(self):
        c = flat(5)
        s = Signal("X", 0, 0, 3.0, 1.0, 0.65)
        r = simulate_trade(c, s, ExitRule("t", 3.0, max_hold_candles=2), Costs(fee=0.001, slip=0))
        self.assertAlmostEqual(r.ret, 0.999 / 1.001 - 1)

    def test_dedupe_keeps_one_signal_per_hour(self):
        sigs = [Signal("X", i, i, 3, 1, 0.65) for i in (10, 11, 12, 30)]
        self.assertEqual([s.i for s in dedupe(sigs)], [10, 30])


if __name__ == "__main__":
    unittest.main()
