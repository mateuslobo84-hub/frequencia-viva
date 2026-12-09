"""Testa cada regra do sistema. Rodar: python -m unittest discover -s trading_agents/tests -t ."""
import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from trading_agents import build_system
from trading_agents.agents import Analyst
from trading_agents.broker import PaperBroker
from trading_agents.config import AnalystConfig, SystemConfig
from trading_agents.data import NewsItem, SimMarket, SimulatedFeed
from trading_agents.ledger import Ledger, LogFailure
from trading_agents.models import Opportunity, OpportunityKind, Role, Side
from trading_agents.pipeline import GovernanceError, Orchestrator


def good_market(**kw):
    base = dict(price=100.0, volume_1h=500_000, price_change_1h_pct=2.5, bid_depth_usd=900_000)
    base.update(kw)
    return SimMarket(**base)


class Base(unittest.TestCase):
    def make(self, markets=None, secondary_override=None, news=True, base_notional=1_000.0,
             equity=10_000.0):
        self.tmp = tempfile.mkdtemp()
        markets = markets or {"GOOD": good_market()}
        items = [NewsItem(s, f"{s} notícia boa", 0.8, 0.9, time.time(), "news")
                 for s in markets] if news else []
        self.primary = SimulatedFeed("p", markets, items)
        sec = {k: replace(v) for k, v in markets.items()}
        sec.update(secondary_override or {})
        self.secondary = SimulatedFeed("s", sec)
        self.broker = PaperBroker(self.primary, starting_equity=equity)
        cfg = SystemConfig(analyst=AnalystConfig(base_notional=base_notional), state_dir=self.tmp)
        self.orch = build_system(cfg, self.primary, self.secondary, self.broker,
                                 known_pairs=set(markets))
        return self.orch

    def events(self, name=None):
        recs = self.orch.ledger.read_all()
        return [r for r in recs if name is None or r["event"] == name]


class TestHappyPath(Base):
    def test_good_signal_executes_and_is_fully_logged(self):
        rep = self.make().run_cycle()
        self.assertEqual(rep.executed, 1)
        self.assertFalse(rep.halted)
        order_id = self.events("EXECUTION")[0]["ref"]
        seq = [r["event"] for r in self.events()]
        for ev in ("OPPORTUNITY", "THESIS", "REVIEW", "RISK_DECISION", "EXECUTION_INTENT", "EXECUTION"):
            self.assertIn(ev, seq)
        # intenção gravada ANTES da execução
        self.assertLess(seq.index("EXECUTION_INTENT"), seq.index("EXECUTION"))
        self.assertTrue(self.orch.ledger.has("EXECUTION_INTENT", order_id))

    def test_executed_trade_matches_approval_exactly(self):
        self.make().run_cycle()
        approved = self.events("EXECUTION_INTENT")[0]["payload"]
        filled = self.events("EXECUTION")[0]["payload"]
        for k in ("symbol", "side", "qty"):
            self.assertEqual(approved[k], filled[k])
        pos = self.broker.open_positions()[0]
        self.assertEqual(pos.stop_price, approved["stop_price"])


class TestNoEvidenceNoTrade(Base):
    def test_opportunity_without_evidence_is_dropped(self):
        orch = self.make()
        orch.scout.scan = lambda: [Opportunity("GOOD", OpportunityKind.VOLUME_SPIKE, Side.BUY, ())]
        rep = orch.run_cycle()
        self.assertEqual(rep.executed, 0)
        self.assertEqual(len(self.events("OPPORTUNITY_DROPPED")), 1)

    def test_noise_rejected_by_analyst(self):
        rep = self.make({"N": SimMarket(price=10, volume_1h=320_000, price_change_1h_pct=0.1)},
                        news=False).run_cycle()
        self.assertEqual(rep.executed, 0)
        self.assertIn("ruído", self.events("THESIS_REJECTED")[0]["payload"]["reason"])


class TestSkepticVetoes(Base):
    def assertVeto(self, rep, text):
        self.assertEqual(rep.executed, 0)
        vetoes = " ".join(v for r in self.events("REVIEW") for v in r["payload"]["vetoes"])
        self.assertIn(text, vetoes)

    def test_data_mismatch(self):
        rep = self.make(secondary_override={"GOOD": good_market(price=102.0)}).run_cycle()
        self.assertVeto(rep, "dados não batem")

    def test_stale_signal(self):
        rep = self.make({"GOOD": good_market(data_lag_sec=300)}).run_cycle()
        self.assertVeto(rep, "desatualizado")

    def test_dangerous_wallets(self):
        rep = self.make({"GOOD": good_market(top10_holder_pct=90, flagged_wallets=1)}).run_cycle()
        self.assertVeto(rep, "carteira")

    def test_thin_liquidity(self):
        rep = self.make({"GOOD": good_market(ask_depth_usd=5_000)}).run_cycle()
        self.assertVeto(rep, "liquidez insuficiente")

    def test_overconfident_without_catalyst(self):
        orch = self.make(news=False)
        opp = orch.scout.scan()[0]
        thesis, _ = orch.analyst.analyze(opp)
        inflated = replace(thesis, confidence=0.99)
        review = orch.skeptic.review(inflated)
        self.assertFalse(review.approved)
        self.assertTrue(any("sem catalisador" in v for v in review.vetoes))


class TestRisk(Base):
    def test_risk_reduces_never_increases(self):
        self.make(base_notional=5_000).run_cycle()
        d = self.events("RISK_DECISION")[0]["payload"]
        self.assertTrue(d["approved"])
        self.assertLess(d["approved_qty"], d["requested_qty"])

    def test_small_request_not_inflated(self):
        self.make(base_notional=100).run_cycle()
        d = self.events("RISK_DECISION")[0]["payload"]
        self.assertLessEqual(d["approved_qty"], d["requested_qty"])

    def test_loss_per_trade_capped(self):
        self.make(base_notional=50_000).run_cycle()
        o = self.events("EXECUTION_INTENT")[0]["payload"]
        loss_if_stopped = o["qty"] * abs(o["reference_price"] - o["stop_price"])
        self.assertLessEqual(loss_if_stopped, 10_000 * 0.005 + 1e-6)

    def test_drawdown_halts_system(self):
        orch = self.make()
        orch.risk.peak_equity = 20_000  # conta já caiu 50% do pico
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("drawdown", rep.halt_reason)


class TestExecutor(Base):
    def _approved_order(self):
        orch = self.make()
        captured = {}
        real = orch.executor.execute
        orch.executor.execute = lambda o: captured.setdefault("o", o) and real(o)
        orch.run_cycle()
        return orch, captured["o"]

    def test_tampered_order_refused(self):
        orch, order = self._approved_order()
        for field, val in (("qty", order.qty * 10), ("side", Side.SELL),
                           ("stop_price", order.stop_price * 0.5), ("symbol", "OTHER")):
            bad = replace(order, **{field: val})
            with self.assertRaisesRegex(Exception, "assinatura"):
                orch.executor.execute(bad)

    def test_unlogged_order_refused(self):
        orch, order = self._approved_order()
        fresh = replace(order, id="order_nao_registrada")
        fresh = replace(fresh, signature=orch.risk._sign(fresh))
        with self.assertRaisesRegex(Exception, "sem registro"):
            orch.executor.execute(fresh)

    def test_duplicate_execution_refused(self):
        orch, order = self._approved_order()
        with self.assertRaisesRegex(Exception, "já executada"):
            orch.executor.execute(order)


class TestHaltRules(Base):
    def test_tool_failure_halts_without_retry(self):
        orch = self.make()
        self.primary.fail_on = {"list_pairs"}
        calls = {"n": 0}
        orig = self.primary._check
        def counting(m):
            calls["n"] += 1
            orig(m)
        self.primary._check = counting
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertEqual(calls["n"], 1)  # tentou uma vez, parou
        # HALT persiste em novos ciclos e em um novo processo
        self.primary.fail_on = set()
        self.assertTrue(orch.run_cycle().halted)
        self.assertTrue((Path(self.tmp) / "HALTED").exists())
        self.assertEqual(len(self.events("CYCLE_START")), 1)

    def test_resume_requires_operator_note(self):
        orch = self.make()
        self.broker.fail = True
        orch.run_cycle()
        with self.assertRaises(ValueError):
            orch.resume("")
        self.broker.fail = False
        orch.resume("corretora voltou, conferido manualmente")
        self.assertFalse(orch.run_cycle().halted)

    def test_log_failure_blocks_trade(self):
        orch = self.make()
        real = orch.ledger.append
        def flaky(event, *a, **k):
            if event == "EXECUTION_INTENT":
                raise LogFailure("disco cheio")
            return real(event, *a, **k)
        orch.ledger.append = flaky
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertEqual(self.broker.open_positions(), [])

    def test_stop_failure_flattens_and_halts(self):
        orch = self.make()
        def boom(*a, **k):
            raise RuntimeError("stop rejeitado")
        self.broker.stop_order = boom
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("stop-loss não foi colocado", rep.halt_reason)
        self.assertEqual(self.broker.open_positions(), [])


class TestGovernance(Base):
    def test_same_object_cannot_hold_two_roles(self):
        orch = self.make()
        with self.assertRaises(GovernanceError):
            Orchestrator(scout=orch.scout, analyst=orch.analyst, skeptic=orch.skeptic,
                         risk=orch.risk, executor=orch.risk, ledger=orch.ledger,
                         broker=self.broker, feed=self.primary, state_dir=self.tmp)

    def test_agent_cannot_approve_own_idea(self):
        orch = self.make()
        real = orch.analyst.analyze
        def forged(opp):
            t, why = real(opp)
            return (replace(t, author=Role.SCOUT) if t else None), why
        orch.analyst.analyze = forged
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("governança", rep.halt_reason)
        self.assertEqual(rep.executed, 0)

    def test_analyst_refuses_own_opportunity(self):
        self.make()
        a = Analyst(self.primary, AnalystConfig())
        opp = Opportunity("GOOD", OpportunityKind.NEWS, Side.BUY, (), author=Role.ANALYST)
        t, why = a.analyze(opp)
        self.assertIsNone(t)


class TestLogger(Base):
    def test_losses_recorded_and_cooldown(self):
        orch = self.make()
        orch.run_cycle()
        for f in (self.primary, self.secondary):
            f.set_price("GOOD", 90.0)
        rep = orch.run_cycle()
        self.assertEqual(rep.closed, 1)
        self.assertEqual(rep.executed, 0)  # cooldown: não reentra
        s = orch.ledger.summary()
        self.assertEqual(s["losses"], 1)
        self.assertLess(s["net_pnl"], 0)

    def test_no_delete_api_and_tamper_detected(self):
        orch = self.make()
        orch.run_cycle()
        self.assertFalse(any(hasattr(orch.ledger, m) for m in ("delete", "remove", "clear", "truncate")))
        path = orch.ledger.path
        lines = path.read_text().splitlines()
        rec = json.loads(lines[1])
        rec["payload"]["note"] = "editado"
        lines[1] = json.dumps(rec)
        path.write_text("\n".join(lines) + "\n")
        ok, _ = orch.ledger.verify_chain()
        self.assertFalse(ok)
        with self.assertRaises(LogFailure):
            Ledger(path)  # recusa iniciar com ledger adulterado

    def test_deleting_a_line_detected(self):
        orch = self.make()
        orch.run_cycle()
        lines = orch.ledger.path.read_text().splitlines()
        del lines[2]
        orch.ledger.path.write_text("\n".join(lines) + "\n")
        self.assertFalse(orch.ledger.verify_chain()[0])


if __name__ == "__main__":
    unittest.main()
