"""Conector Binance Spot: dados de mercado (BinanceData) e corretora (BinanceBroker).

- Chaves NUNCA ficam no código: vêm de variáveis de ambiente (ver live.py).
- Uma chamada por operação, sem retry. Erro = ToolFailure = sistema para.
- Spot não permite venda a descoberto: sinais de venda são bloqueados pelo RISK.
- Na chave da API, habilite só "Spot Trading". NUNCA habilite saque (withdraw).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode

from ..broker import Broker, BrokerAck, Position
from ..data import Depth, HolderInfo, MarketData, NewsItem, NotCovered, Quote, ToolFailure, VolumeStats
from ..models import Side, TradeOutcome
from .http import Transport, UrllibTransport, parse_json

MAINNET = "https://api.binance.com"
PUBLIC_DATA = "https://data-api.binance.vision"   # espelho oficial só de dados públicos
TESTNET = "https://testnet.binance.vision"


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def fmt(x: float | Decimal) -> str:
    """Número sem notação científica, como a Binance exige."""
    d = Decimal(str(x)).normalize()
    return format(d, "f")


class BinanceClient:
    def __init__(self, base_url: str = MAINNET, api_key: str = "", api_secret: str = "",
                 transport: Transport | None = None, now: Callable[[], float] = time.time,
                 recv_window: int = 5000, exchange_info_ttl: int = 600):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._secret = api_secret
        self.t = transport or UrllibTransport()
        self.now = now
        self.recv_window = recv_window
        self.time_offset = 0.0
        self._info: dict | None = None
        self._info_ts = 0.0
        self._info_ttl = exchange_info_ttl

    # -------------------------------------------------------------- HTTP
    def _call(self, method: str, path: str, params: dict | None = None, signed: bool = False):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if signed:
            if not (self.api_key and self._secret):
                raise ToolFailure("chave da Binance ausente para chamada autenticada")
            params["recvWindow"] = self.recv_window
            params["timestamp"] = int((self.now() + self.time_offset) * 1000)
            q = urlencode(params)
            q += "&signature=" + sign(self._secret, q)
            headers["X-MBX-APIKEY"] = self.api_key
        else:
            q = urlencode(params)
        url = f"{self.base_url}{path}" + (f"?{q}" if q else "")
        status, body = self.t.request(method, url, headers)
        data = parse_json(status, body, f"binance {path}")
        if status != 200:
            code = data.get("code") if isinstance(data, dict) else None
            msg = data.get("msg") if isinstance(data, dict) else body[:200]
            if status in (418, 429):
                raise ToolFailure(f"binance rate limit (HTTP {status}): {msg}. Parado para não ser banido.")
            if status == 451:
                raise ToolFailure("binance bloqueou esta localização (HTTP 451)")
            if code == -1121:
                raise NotCovered(f"binance: símbolo inválido ({msg})")
            raise ToolFailure(f"binance {method} {path} HTTP {status} código {code}: {msg}")
        return data

    def get(self, path, params=None, signed=False):
        return self._call("GET", path, params, signed)

    def post(self, path, params=None):
        return self._call("POST", path, params, signed=True)

    def delete(self, path, params=None):
        return self._call("DELETE", path, params, signed=True)

    def sync_time(self) -> None:
        server = self.get("/api/v3/time")["serverTime"] / 1000
        self.time_offset = server - self.now()

    # ------------------------------------------------------- exchangeInfo
    def exchange_info(self) -> dict:
        if self._info is None or self.now() - self._info_ts > self._info_ttl:
            raw = self.get("/api/v3/exchangeInfo")
            self._info = {s["symbol"]: s for s in raw["symbols"]}
            self._info_ts = self.now()
        return self._info

    def symbol_info(self, symbol: str) -> dict:
        info = self.exchange_info().get(symbol)
        if info is None:
            raise NotCovered(f"binance não lista {symbol}")
        return info

    def filters(self, symbol: str) -> dict[str, dict]:
        return {f["filterType"]: f for f in self.symbol_info(symbol)["filters"]}


# ==========================================================================
# Dados de mercado
# ==========================================================================
class BinanceData(MarketData):
    """Scanner sobre uma watchlist + detecção de pares novos.

    Varrer todos os ~400 pares a cada ciclo estoura o limite de peso da API,
    então volume/liquidez são varridos só na watchlist. Pares listados depois
    que o robô ligou entram automaticamente na varredura.
    """

    def __init__(self, client: BinanceClient, watchlist: list[str], quote_asset: str = "USDT",
                 depth_limit: int = 500, depth_window_sec: int = 300,
                 news_source: Callable[[], list[NewsItem]] | None = None,
                 holder_source: Callable[[str], HolderInfo] | None = None):
        self.c = client
        self.name = "binance"
        self.watchlist = [s.upper() for s in watchlist]
        self.quote_asset = quote_asset
        self.depth_limit = depth_limit
        self.depth_window_sec = depth_window_sec
        self.news_source = news_source
        self.holder_source = holder_source
        self._baseline_pairs: set[str] | None = None
        self._depth_base: dict[str, tuple[float, float, float]] = {}

    def _trading(self) -> set[str]:
        return {s for s, i in self.c.exchange_info().items()
                if i.get("status") == "TRADING" and i.get("quoteAsset") == self.quote_asset
                and i.get("isSpotTradingAllowed", True)}

    def list_pairs(self) -> list[str]:
        trading = self._trading()
        if self._baseline_pairs is None:
            self._baseline_pairs = trading
        missing = [s for s in self.watchlist if s not in trading]
        if missing:
            raise ToolFailure(f"watchlist tem símbolos que não estão negociando: {missing}")
        return sorted(set(self.watchlist) | (trading - self._baseline_pairs))

    def quote(self, symbol: str) -> Quote:
        d = self.c.get("/api/v3/ticker/bookTicker", {"symbol": symbol})
        bid, ask = float(d["bidPrice"]), float(d["askPrice"])
        if bid <= 0 or ask <= 0:
            raise NotCovered(f"{symbol} sem book")
        return Quote(symbol, bid, ask, (bid + ask) / 2, self.c.now(), self.name)

    def volume_stats(self, symbol: str) -> VolumeStats:
        # 5m x 300 = ~25h. Última hora = 12 velas (inclui a vela em andamento).
        k = self.c.get("/api/v3/klines", {"symbol": symbol, "interval": "5m", "limit": 300})
        if len(k) < 12:
            return VolumeStats(symbol, sum(float(x[7]) for x in k), 0.0, 0.0, self.c.now(), self.name)
        last, prev = k[-12:], k[:-12]
        vol_1h = sum(float(x[7]) for x in last)              # volume em USDT
        avg_1h = sum(float(x[7]) for x in prev) / (len(prev) / 12) if len(prev) >= 12 else 0.0
        o, c = float(last[0][1]), float(last[-1][4])
        chg = (c - o) / o * 100 if o else 0.0
        return VolumeStats(symbol, vol_1h, avg_1h, round(chg, 4), self.c.now(), self.name)

    def depth(self, symbol: str) -> Depth:
        d = self.c.get("/api/v3/depth", {"symbol": symbol, "limit": self.depth_limit})
        bids = [(float(p), float(q)) for p, q in d["bids"]]
        asks = [(float(p), float(q)) for p, q in d["asks"]]
        if not bids or not asks:
            raise NotCovered(f"{symbol} com book vazio")
        mid = (bids[0][0] + asks[0][0]) / 2
        # se o book retornado não chegar a ±1%, o valor fica subestimado (conservador)
        bid_d = sum(p * q for p, q in bids if p >= mid * 0.99)
        ask_d = sum(p * q for p, q in asks if p <= mid * 1.01)
        now = self.c.now()
        base = self._depth_base.get(symbol)
        if base is None:
            base = (now, bid_d, ask_d)
            self._depth_base[symbol] = base
        prev_bid, prev_ask = base[1], base[2]
        if now - base[0] >= self.depth_window_sec:
            self._depth_base[symbol] = (now, bid_d, ask_d)
        return Depth(symbol, bid_d, ask_d, prev_bid, prev_ask, now, self.name)

    def news(self) -> list[NewsItem]:
        return self.news_source() if self.news_source else []

    def holders(self, symbol: str) -> HolderInfo:
        if self.holder_source:
            return self.holder_source(symbol)
        return HolderInfo(symbol, float("nan"), -1, self.c.now(), "sem_fonte_onchain")


# ==========================================================================
# Corretora
# ==========================================================================
TERMINAL_BAD = {"CANCELED", "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH"}


class BinanceBroker(Broker):
    supports_short = False

    def __init__(self, client: BinanceClient, data: BinanceData, quote_asset: str = "USDT",
                 state_file: str | Path | None = None, fee_bps: float = 10.0,
                 stop_limit_buffer_pct: float = 0.5):
        self.c = client
        self.data = data
        self.quote_asset = quote_asset
        self.fee_bps = fee_bps
        self.stop_limit_buffer_pct = stop_limit_buffer_pct
        self.state_file = Path(state_file) if state_file else None
        self.positions: dict[str, Position] = {}
        self._submitted: set[str] = set()
        self._net_qty: dict[str, float] = {}
        self._load()

    # ------------------------------------------------------- persistência
    def _load(self):
        if self.state_file and self.state_file.exists():
            s = json.loads(self.state_file.read_text())
            self._submitted = set(s.get("submitted", []))
            for p in s.get("positions", []):
                p["side"] = Side(p["side"])
                self.positions[p["order_id"]] = Position(**p)

    def _save(self):
        if not self.state_file:
            return
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "submitted": sorted(self._submitted),
            "positions": [{**p.__dict__, "side": p.side.value} for p in self.positions.values()],
        }, indent=1))
        tmp.replace(self.state_file)

    # ------------------------------------------------------- arredondamento
    def _step(self, symbol: str) -> tuple[Decimal, Decimal, Decimal]:
        f = self.c.filters(symbol)
        lot = f.get("LOT_SIZE", {})
        mkt = f.get("MARKET_LOT_SIZE", {})
        step = Decimal(mkt.get("stepSize", "0"))
        if step <= 0:
            step = Decimal(lot.get("stepSize", "0"))
        min_q = Decimal(lot.get("minQty", "0"))
        max_q = min(Decimal(lot.get("maxQty", "1e30")),
                    Decimal(mkt.get("maxQty", "1e30")) if Decimal(mkt.get("maxQty", "0")) > 0 else Decimal("1e30"))
        return step, min_q, max_q

    def normalize_qty(self, symbol: str, qty: float) -> float:
        step, min_q, max_q = self._step(symbol)
        q = min(Decimal(str(qty)), max_q)
        if step > 0:
            q = (q / step).to_integral_value(rounding=ROUND_FLOOR) * step
        if q < min_q or q <= 0:
            return 0.0
        return float(fmt(q))

    def _tick(self, symbol: str) -> Decimal:
        return Decimal(self.c.filters(symbol).get("PRICE_FILTER", {}).get("tickSize", "0"))

    def _round_price(self, symbol: str, price: float, up: bool) -> float:
        tick = self._tick(symbol)
        p = Decimal(str(price))
        if tick > 0:
            p = (p / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * tick
        return float(fmt(p))

    def normalize_stop(self, symbol: str, stop: float, side: Side) -> float:
        # compra: stop abaixo da entrada -> arredonda para CIMA (mais perto da entrada)
        return self._round_price(symbol, stop, up=(side is Side.BUY))

    def min_notional(self, symbol: str) -> float:
        f = self.c.filters(symbol)
        n = f.get("NOTIONAL")
        if n and n.get("applyMinToMarket", True):
            return float(n.get("minNotional", 0))
        m = f.get("MIN_NOTIONAL")
        if m and m.get("applyToMarket", True):
            return float(m.get("minNotional", 0))
        return 0.0

    # ----------------------------------------------------------------- conta
    def equity(self) -> float:
        """Capital = saldo em USDT + valor das posições abertas por ESTE robô.
        Outras moedas na conta são ignoradas de propósito (conservador)."""
        acct = self.c.get("/api/v3/account", {"omitZeroBalances": "true"}, signed=True)
        cash = sum(float(b["free"]) + float(b["locked"]) for b in acct["balances"]
                   if b["asset"] == self.quote_asset)
        pos_val = sum(p.qty * self.data.quote(p.symbol).bid for p in self.positions.values())
        return cash + pos_val

    def open_positions(self) -> list[Position]:
        return list(self.positions.values())

    def has_order(self, client_order_id: str) -> bool:
        return client_order_id in self._submitted

    # ---------------------------------------------------------------- ordens
    def market_order(self, client_order_id, symbol, side, qty) -> BrokerAck:
        if client_order_id in self._submitted:
            raise ToolFailure(f"ordem duplicada {client_order_id}")
        self._submitted.add(client_order_id)
        self._save()  # grava ANTES de enviar: se cair no meio, não reenvia
        r = self.c.post("/api/v3/order", {
            "symbol": symbol, "side": side.value.upper(), "type": "MARKET",
            "quantity": fmt(qty), "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL",
        })
        executed = float(r.get("executedQty", 0))
        quote_qty = float(r.get("cummulativeQuoteQty", 0))
        avg = quote_qty / executed if executed else 0.0
        if side is Side.BUY:
            base = self.c.symbol_info(symbol)["baseAsset"]
            fee_base = sum(float(f["commission"]) for f in r.get("fills", [])
                           if f.get("commissionAsset") == base)
            self._net_qty[client_order_id] = executed - fee_base
        return BrokerAck(str(r.get("orderId")), r.get("clientOrderId", client_order_id),
                         symbol, side, executed, avg)

    def stop_order(self, client_order_id, symbol, side, qty, stop_price) -> str:
        # Na compra, a taxa pode ser cobrada na própria moeda: o stop cobre o que de fato chegou.
        held = self._net_qty.get(client_order_id, qty)
        stop_qty = self.normalize_qty(symbol, min(qty, held))
        if stop_qty <= 0:
            raise ToolFailure(f"quantidade do stop ficou zero ({held}) após taxa/arredondamento")
        types = self.c.symbol_info(symbol).get("orderTypes", [])
        params = {"symbol": symbol, "side": side.value.upper(), "quantity": fmt(stop_qty),
                  "stopPrice": fmt(stop_price), "newClientOrderId": client_order_id + ":stop"}
        if "STOP_LOSS" in types:
            params["type"] = "STOP_LOSS"          # vira ordem a mercado quando bate
        elif "STOP_LOSS_LIMIT" in types:
            buf = self.stop_limit_buffer_pct / 100
            limit = stop_price * (1 - buf) if side is Side.SELL else stop_price * (1 + buf)
            params.update(type="STOP_LOSS_LIMIT", timeInForce="GTC",
                          price=fmt(self._round_price(symbol, limit, up=(side is Side.BUY))))
        else:
            raise ToolFailure(f"{symbol} não aceita ordem de stop")
        r = self.c.post("/api/v3/order", params)
        self._net_qty[client_order_id] = stop_qty
        return str(r["orderId"])

    def register_position(self, pos: Position) -> None:
        pos.qty = self._net_qty.get(pos.order_id, pos.qty)
        self.positions[pos.order_id] = pos
        self._save()

    def poll_closed(self) -> list[TradeOutcome]:
        out = []
        for p in list(self.positions.values()):
            o = self.c.get("/api/v3/order", {"symbol": p.symbol,
                                             "origClientOrderId": p.order_id + ":stop"}, signed=True)
            st = o.get("status")
            if st == "FILLED":
                ex = float(o["executedQty"])
                exit_px = float(o["cummulativeQuoteQty"]) / ex if ex else p.stop_price
                sign_ = 1 if p.side is Side.BUY else -1
                fees = (p.entry_price + exit_px) * p.qty * self.fee_bps / 10_000
                pnl = sign_ * p.qty * (exit_px - p.entry_price) - fees
                del self.positions[p.order_id]
                self._save()
                out.append(TradeOutcome(p.order_id, p.symbol, p.side, p.qty, p.entry_price,
                                        exit_px, round(pnl, 2), "stop_loss"))
            elif st in TERMINAL_BAD:
                raise ToolFailure(
                    f"stop de {p.symbol} ({p.order_id}) está {st}: posição SEM proteção. "
                    "Verifique na Binance antes de retomar.")
        return out

    # usado só pelo teste de conexão
    def cancel_stop(self, symbol: str, client_order_id: str) -> dict:
        return self.c.delete("/api/v3/order", {"symbol": symbol,
                                               "origClientOrderId": client_order_id + ":stop"})
