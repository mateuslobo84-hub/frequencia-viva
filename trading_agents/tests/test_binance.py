"""Conector Binance contra uma Binance FALSA (formato de resposta da API oficial).
Nada aqui acessa a internet."""
import json
import tempfile
import unittest
from urllib.parse import parse_qsl, urlparse

from trading_agents import build_system
from trading_agents.config import SkepticConfig, SystemConfig
from trading_agents.data import NotCovered, ToolFailure
from trading_agents.exchanges.binance import BinanceBroker, BinanceClient, BinanceData, sign
from trading_agents.exchanges.okx import OkxQuoteFeed
from trading_agents.models import Side

KEY, SECRET = "k", "s"


class FakeBinance:
    def __init__(self, price=100.0, vol_spike=5.0, fee_base=0.001):
        self.price = price
        self.vol_spike = vol_spike
        self.fee_base = fee_base
        self.orders: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_status: int | None = None
        self.partial = False
        self.usdt = 10_000.0

    def ok(self, data):
        return 200, json.dumps(data)

    def request(self, method, url, headers):
        u = urlparse(url)
        q = dict(parse_qsl(u.query))
        self.calls.append((method, u.path))
        if self.fail_status:
            return self.fail_status, json.dumps({"code": -1003, "msg": "Too many requests"})
        if "signature" in q:
            raw = u.query.rsplit("&signature=", 1)[0]
            assert headers.get("X-MBX-APIKEY") == KEY
            assert sign(SECRET, raw) == q["signature"], "assinatura inválida"
        p = u.path
        if p == "/api/v3/time":
            import time
            return self.ok({"serverTime": int(time.time() * 1000)})
        if p == "/api/v3/exchangeInfo":
            return self.ok({"symbols": [{
                "symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT",
                "isSpotTradingAllowed": True,
                "orderTypes": ["LIMIT", "MARKET", "STOP_LOSS", "STOP_LOSS_LIMIT"],
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "9000"},
                    {"filterType": "NOTIONAL", "minNotional": "5.0", "applyMinToMarket": True},
                ]}]})
        if p == "/api/v3/ticker/bookTicker":
            if q["symbol"] != "BTCUSDT":
                return 400, json.dumps({"code": -1121, "msg": "Invalid symbol."})
            return self.ok({"symbol": "BTCUSDT", "bidPrice": f"{self.price:.2f}",
                            "askPrice": f"{self.price + 0.01:.2f}"})
        if p == "/api/v3/klines":
            k = []
            for i in range(300):
                last = i >= 288
                vol = 10_000 * (self.vol_spike if last else 1)
                o = self.price / 1.025 if i == 288 else self.price
                k.append([0, str(o), "0", "0", str(self.price), "0", 0, str(vol), 0, "0", "0", "0"])
            return self.ok(k)
        if p == "/api/v3/depth":
            bids = [[f"{self.price * (1 - i / 1000):.2f}", "50"] for i in range(10)]
            asks = [[f"{self.price * (1 + i / 1000) + 0.01:.2f}", "20"] for i in range(10)]
            return self.ok({"lastUpdateId": 1, "bids": bids, "asks": asks})
        if p == "/api/v3/account":
            return self.ok({"balances": [{"asset": "USDT", "free": str(self.usdt), "locked": "0"}]})
        if p == "/api/v3/order" and method == "POST":
            cid = q["newClientOrderId"]
            qty = float(q["quantity"])
            if q["type"] == "MARKET":
                ex = qty / 2 if self.partial else qty
                fills = [{"price": str(self.price), "qty": str(ex),
                          "commission": str(ex * self.fee_base) if q["side"] == "BUY" else "0",
                          "commissionAsset": "BTC"}]
                o = {"orderId": len(self.orders) + 1, "clientOrderId": cid, "status": "FILLED",
                     "executedQty": f"{ex:.8f}", "cummulativeQuoteQty": str(ex * self.price),
                     "fills": fills, "type": "MARKET", "side": q["side"]}
            else:
                o = {"orderId": len(self.orders) + 1, "clientOrderId": cid, "status": "NEW",
                     "executedQty": "0", "cummulativeQuoteQty": "0", "type": q["type"],
                     "stopPrice": q["stopPrice"], "origQty": q["quantity"], "side": q["side"]}
            self.orders[cid] = o
            return self.ok(o)
        if p == "/api/v3/order" and method == "GET":
            o = self.orders.get(q["origClientOrderId"])
            return self.ok(o) if o else (400, json.dumps({"code": -2013, "msg": "Order does not exist."}))
        if p == "/api/v3/order" and method == "DELETE":
            self.orders[q["origClientOrderId"]]["status"] = "CANCELED"
            return self.ok(self.orders[q["origClientOrderId"]])
        return 404, json.dumps({"code": -1, "msg": f"rota fake inexistente {p}"})

    def trigger_stop(self, cid, price):
        o = self.orders[cid + ":stop"]
        o.update(status="FILLED", executedQty=o["origQty"],
                 cummulativeQuoteQty=str(float(o["origQty"]) * price))


class FakeOkx:
    def __init__(self, price=100.0, listed=True):
        self.price, self.listed = price, listed

    def request(self, method, url, headers):
        import time
        if not self.listed:
            return 200, json.dumps({"code": "51001", "msg": "Instrument ID does not exist", "data": []})
        return 200, json.dumps({"code": "0", "msg": "", "data": [{
            "instId": "BTC-USDT", "last": str(self.price), "bidPx": str(self.price),
            "askPx": str(self.price + 0.01), "ts": str(int(time.time() * 1000))}]})


def build(fake=None, okx=None, live=True):
    fake = fake or FakeBinance()
    client = BinanceClient("https://fake", KEY, SECRET, transport=fake)
    data = BinanceData(client, ["BTCUSDT"])
    tmp = tempfile.mkdtemp()
    broker = BinanceBroker(client, data, state_file=f"{tmp}/positions.json")
    cfg = SystemConfig(skeptic=SkepticConfig(holder_check_exempt=frozenset({"BTCUSDT"})), state_dir=tmp)
    orch = build_system(cfg, data, OkxQuoteFeed(transport=okx or FakeOkx()), broker)
    return orch, fake, broker, tmp


class TestSigning(unittest.TestCase):
    def test_official_doc_vector(self):
        secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
        query = ("symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
                 "&recvWindow=5000&timestamp=1499827319559")
        self.assertEqual(sign(secret, query),
                         "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71")

    def test_signed_call_without_keys_fails(self):
        c = BinanceClient("https://fake", transport=FakeBinance())
        with self.assertRaises(ToolFailure):
            c.get("/api/v3/account", signed=True)


class TestFilters(unittest.TestCase):
    def setUp(self):
        _, _, self.b, _ = build()

    def test_qty_floors_to_step(self):
        self.assertEqual(self.b.normalize_qty("BTCUSDT", 1.23456), 1.234)
        self.assertEqual(self.b.normalize_qty("BTCUSDT", 0.0004), 0.0)

    def test_stop_rounds_toward_entry(self):
        self.assertEqual(self.b.normalize_stop("BTCUSDT", 97.0049, Side.BUY), 97.01)
        self.assertEqual(self.b.normalize_stop("BTCUSDT", 103.0051, Side.SELL), 103.0)

    def test_min_notional(self):
        self.assertEqual(self.b.min_notional("BTCUSDT"), 5.0)


class TestData(unittest.TestCase):
    def test_volume_and_depth(self):
        orch, *_ = build()
        d = orch.scout.feed
        v = d.volume_stats("BTCUSDT")
        self.assertAlmostEqual(v.volume_1h / v.avg_volume_1h, 5.0)
        self.assertAlmostEqual(v.price_change_1h_pct, 2.5, places=2)
        dep = d.depth("BTCUSDT")
        self.assertGreater(dep.bid_depth_usd, dep.ask_depth_usd)


class TestLivePipeline(unittest.TestCase):
    def test_buy_executes_with_stop_net_of_fee(self):
        orch, fake, broker, _ = build()
        rep = orch.run_cycle()
        self.assertEqual(rep.executed, 1, rep)
        market = [o for o in fake.orders.values() if o["type"] == "MARKET"][0]
        stop = [o for o in fake.orders.values() if o["type"] == "STOP_LOSS"][0]
        self.assertEqual(stop["side"], "SELL")
        # stop cobre o que chegou após a taxa cobrada em BTC
        self.assertLessEqual(float(stop["origQty"]), float(market["executedQty"]) * (1 - fake.fee_base) + 1e-9)
        self.assertEqual(len(broker.open_positions()), 1)

    def test_stop_fill_logs_loss(self):
        orch, fake, broker, _ = build()
        orch.run_cycle()
        cid = broker.open_positions()[0].order_id
        fake.trigger_stop(cid, 96.5)
        rep = orch.run_cycle()
        self.assertEqual(rep.closed, 1)
        s = orch.ledger.summary()
        self.assertEqual(s["losses"], 1)
        self.assertLess(s["net_pnl"], 0)

    def test_stop_canceled_halts(self):
        orch, fake, broker, _ = build()
        orch.run_cycle()
        cid = broker.open_positions()[0].order_id
        fake.orders[cid + ":stop"]["status"] = "CANCELED"
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("SEM proteção", rep.halt_reason)

    def test_sell_signal_blocked_on_spot(self):
        fake = FakeBinance()
        orch, fake, _, _ = build(fake)
        fake.price = 100.0
        # força preço caindo: a vela de 1h abre acima -> SCOUT sinaliza venda
        real = fake.request
        def falling(m, url, h):
            st, body = real(m, url, h)
            if "/klines" in url:
                k = json.loads(body)
                k[288][1] = str(fake.price * 1.03)
                body = json.dumps(k)
            return st, body
        fake.request = falling
        orch.run_cycle()
        decisions = [r["payload"] for r in orch.ledger.read_all() if r["event"] == "RISK_DECISION"]
        self.assertTrue(decisions)
        self.assertIn("descoberto", decisions[0]["reasons"][0])
        self.assertFalse([o for o in fake.orders.values()])

    def test_rate_limit_halts_after_one_call(self):
        fake = FakeBinance()
        orch, fake, _, _ = build(fake)
        fake.fail_status = 429
        n0 = len(fake.calls)
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("rate limit", rep.halt_reason)
        self.assertEqual(len(fake.calls) - n0, 1)

    def test_okx_missing_symbol_vetoes_not_halts(self):
        orch, fake, _, _ = build(okx=FakeOkx(listed=False))
        rep = orch.run_cycle()
        self.assertFalse(rep.halted)
        self.assertEqual(rep.executed, 0)
        self.assertEqual(rep.vetoed, 1)

    def test_okx_price_divergence_vetoes(self):
        orch, *_ = build(okx=FakeOkx(price=103.0))
        rep = orch.run_cycle()
        self.assertEqual(rep.executed, 0)
        self.assertEqual(rep.vetoed, 1)

    def test_partial_fill_flattens_and_halts(self):
        fake = FakeBinance()
        fake.partial = True
        orch, fake, broker, _ = build(fake)
        rep = orch.run_cycle()
        self.assertTrue(rep.halted)
        self.assertIn("zerada em emergência", rep.halt_reason)
        self.assertTrue(any(k.endswith(":emergency") for k in fake.orders))

    def test_positions_survive_restart(self):
        orch, fake, broker, tmp = build()
        orch.run_cycle()
        b2 = BinanceBroker(broker.c, broker.data, state_file=f"{tmp}/positions.json")
        self.assertEqual(len(b2.open_positions()), 1)
        self.assertTrue(b2.has_order(b2.open_positions()[0].order_id))

    def test_new_symbol_without_holder_data_vetoed(self):
        orch, *_ = build()
        orch.skeptic.cfg = SkepticConfig(holder_check_exempt=frozenset())
        rep = orch.run_cycle()
        self.assertEqual(rep.executed, 0)
        vetoes = [v for r in orch.ledger.read_all() if r["event"] == "REVIEW" for v in r["payload"]["vetoes"]]
        self.assertTrue(any("carteiras" in v for v in vetoes))


class TestOkx(unittest.TestCase):
    def test_unmappable_symbol(self):
        with self.assertRaises(NotCovered):
            OkxQuoteFeed(transport=FakeOkx()).quote("BTCEUR")


if __name__ == "__main__":
    unittest.main()
