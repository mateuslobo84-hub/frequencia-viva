"""Corretora. Só existe implementação PAPER (simulada).

Para operar com dinheiro real, implemente `Broker` com a API da sua corretora
e passe pelos mesmos testes. Faça isso só depois de rodar em paper por um bom
tempo e revisar o ledger.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from .data import MarketData, ToolFailure
from .models import Side, TradeOutcome, new_id


@dataclass(frozen=True)
class BrokerAck:
    order_id: str
    client_order_id: str
    symbol: str
    side: Side
    qty: float
    avg_price: float


@dataclass
class Position:
    order_id: str
    symbol: str
    side: Side
    qty: float
    entry_price: float
    stop_price: float
    stop_order_id: str
    opened_at: float = field(default_factory=time.time)


class Broker(ABC):
    supports_short: bool = True     # spot (Binance) = False

    def normalize_qty(self, symbol: str, qty: float) -> float:
        """Arredonda PARA BAIXO ao lote aceito pela corretora."""
        return qty

    def normalize_stop(self, symbol: str, stop: float, side: Side) -> float:
        """Arredonda o stop ao tick, sempre na direção da entrada (stop mais justo)."""
        return stop

    def min_notional(self, symbol: str) -> float:
        return 0.0

    @abstractmethod
    def poll_closed(self) -> list[TradeOutcome]:
        """Posições encerradas desde a última chamada (ex.: stop executado)."""

    @abstractmethod
    def equity(self) -> float: ...
    @abstractmethod
    def open_positions(self) -> list[Position]: ...
    @abstractmethod
    def market_order(self, client_order_id: str, symbol: str, side: Side, qty: float) -> BrokerAck: ...
    @abstractmethod
    def stop_order(self, client_order_id: str, symbol: str, side: Side, qty: float,
                   stop_price: float) -> str: ...
    @abstractmethod
    def has_order(self, client_order_id: str) -> bool: ...

    def register_position(self, pos: Position) -> None:
        """Corretoras reais já rastreiam posições; o paper precisa disso."""


class PaperBroker(Broker):
    def __init__(self, feed: MarketData, starting_equity: float = 10_000.0,
                 fee_bps: float = 10.0):
        self.feed = feed
        self.cash = starting_equity
        self.fee_bps = fee_bps
        self.positions: dict[str, Position] = {}
        self._client_ids: set[str] = set()
        self.fail = False  # para testes: simula corretora fora do ar

    def _check(self):
        if self.fail:
            raise ToolFailure("corretora indisponível (simulado)")

    def equity(self) -> float:
        self._check()
        eq = self.cash
        for p in self.positions.values():
            px = self.feed.quote(p.symbol).mid
            sign = 1 if p.side is Side.BUY else -1
            eq += p.qty * p.entry_price + sign * p.qty * (px - p.entry_price)
        return eq

    def open_positions(self) -> list[Position]:
        self._check()
        return list(self.positions.values())

    def has_order(self, client_order_id: str) -> bool:
        return client_order_id in self._client_ids

    def market_order(self, client_order_id, symbol, side, qty) -> BrokerAck:
        self._check()
        if client_order_id in self._client_ids:
            raise ToolFailure(f"ordem duplicada {client_order_id}")
        q = self.feed.quote(symbol)
        price = q.ask if side is Side.BUY else q.bid
        notional = price * qty
        fee = notional * self.fee_bps / 10_000
        self.cash -= notional + fee
        self._client_ids.add(client_order_id)
        return BrokerAck(new_id("brk"), client_order_id, symbol, side, qty, price)

    def stop_order(self, client_order_id, symbol, side, qty, stop_price) -> str:
        self._check()
        sid = new_id("stop")
        self._client_ids.add(client_order_id + ":stop")
        return sid

    def register_position(self, pos: Position) -> None:
        self.positions[pos.order_id] = pos

    def poll_closed(self) -> list[TradeOutcome]:
        """No paper, o stop é simulado aqui: executa no pior entre stop e preço atual."""
        out = []
        for p in list(self.positions.values()):
            q = self.feed.quote(p.symbol)
            hit = (q.bid <= p.stop_price) if p.side is Side.BUY else (q.ask >= p.stop_price)
            if not hit:
                continue
            exit_px = min(q.bid, p.stop_price) if p.side is Side.BUY else max(q.ask, p.stop_price)
            pnl = self.close_position(p.order_id, exit_px)
            out.append(TradeOutcome(p.order_id, p.symbol, p.side, p.qty, p.entry_price,
                                    exit_px, round(pnl, 2), "stop_loss"))
        return out

    def close_position(self, order_id: str, price: float) -> float:
        """Fecha a posição e devolve o PnL (inclui taxa de saída)."""
        p = self.positions.pop(order_id)
        sign = 1 if p.side is Side.BUY else -1
        gross = sign * p.qty * (price - p.entry_price)
        fee_in = p.qty * p.entry_price * self.fee_bps / 10_000
        fee_out = p.qty * price * self.fee_bps / 10_000
        self.cash += p.qty * p.entry_price + gross - fee_out
        return gross - fee_in - fee_out
