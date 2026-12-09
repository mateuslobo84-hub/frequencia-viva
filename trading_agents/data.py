"""Fontes de dados de mercado.

`MarketData` é a interface. Para operar de verdade, implemente um adaptador
(ex.: usando ccxt / API da corretora / API de notícias / on-chain) com os
mesmos métodos. `SimulatedFeed` serve para testes e demonstração.

Qualquer falha de ferramenta deve virar `ToolFailure`: o orquestrador para
na primeira falha e não fica tentando em loop.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Callable


class ToolFailure(RuntimeError):
    """Uma ferramenta externa (dados, corretora) quebrou."""


class NotCovered(Exception):
    """A fonte funciona, mas não tem esse dado/símbolo. Não é quebra: é falta de evidência."""


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    last: float
    ts: float
    source: str

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> float:
        return (self.ask - self.bid) / self.mid * 10_000 if self.mid else float("inf")


@dataclass(frozen=True)
class VolumeStats:
    symbol: str
    volume_1h: float
    avg_volume_1h: float
    price_change_1h_pct: float
    ts: float
    source: str


@dataclass(frozen=True)
class Depth:
    symbol: str
    bid_depth_usd: float        # profundidade até -1% do preço
    ask_depth_usd: float        # profundidade até +1% do preço
    prev_bid_depth_usd: float   # mesma medida na janela anterior
    prev_ask_depth_usd: float
    ts: float
    source: str


@dataclass(frozen=True)
class NewsItem:
    symbol: str
    headline: str
    sentiment: float    # -1 .. 1
    relevance: float    # 0 .. 1
    ts: float
    source: str


@dataclass(frozen=True)
class HolderInfo:
    symbol: str
    top10_holder_pct: float      # nan = sem dado
    flagged_wallets: int         # -1 = sem dado
    ts: float
    source: str


class MarketData(ABC):
    name: str

    @abstractmethod
    def list_pairs(self) -> list[str]: ...
    @abstractmethod
    def quote(self, symbol: str) -> Quote: ...
    @abstractmethod
    def volume_stats(self, symbol: str) -> VolumeStats: ...
    @abstractmethod
    def depth(self, symbol: str) -> Depth: ...
    @abstractmethod
    def news(self) -> list[NewsItem]: ...
    @abstractmethod
    def holders(self, symbol: str) -> HolderInfo: ...


# --------------------------------------------------------------------------
# Simulação
# --------------------------------------------------------------------------
@dataclass
class SimMarket:
    price: float
    spread_bps: float = 5.0
    volume_1h: float = 100_000.0
    avg_volume_1h: float = 100_000.0
    price_change_1h_pct: float = 0.0
    bid_depth_usd: float = 500_000.0
    ask_depth_usd: float = 500_000.0
    prev_bid_depth_usd: float = 500_000.0
    prev_ask_depth_usd: float = 500_000.0
    top10_holder_pct: float = 20.0
    flagged_wallets: int = 0
    data_lag_sec: float = 0.0           # simula dado desatualizado


@dataclass
class SimulatedFeed(MarketData):
    name: str
    markets: dict[str, SimMarket]
    news_items: list[NewsItem] = field(default_factory=list)
    now: Callable[[], float] = time.time
    fail_on: set[str] = field(default_factory=set)   # métodos que devem quebrar

    def _check(self, method: str) -> None:
        if method in self.fail_on:
            raise ToolFailure(f"{self.name}.{method} indisponível (simulado)")

    def _m(self, symbol: str) -> SimMarket:
        if symbol not in self.markets:
            raise ToolFailure(f"{self.name}: símbolo desconhecido {symbol}")
        return self.markets[symbol]

    def _ts(self, m: SimMarket) -> float:
        return self.now() - m.data_lag_sec

    def list_pairs(self) -> list[str]:
        self._check("list_pairs")
        return sorted(self.markets)

    def quote(self, symbol: str) -> Quote:
        self._check("quote")
        m = self._m(symbol)
        half = m.price * m.spread_bps / 20_000
        return Quote(symbol, m.price - half, m.price + half, m.price, self._ts(m), self.name)

    def volume_stats(self, symbol: str) -> VolumeStats:
        self._check("volume_stats")
        m = self._m(symbol)
        return VolumeStats(symbol, m.volume_1h, m.avg_volume_1h, m.price_change_1h_pct,
                           self._ts(m), self.name)

    def depth(self, symbol: str) -> Depth:
        self._check("depth")
        m = self._m(symbol)
        return Depth(symbol, m.bid_depth_usd, m.ask_depth_usd, m.prev_bid_depth_usd,
                     m.prev_ask_depth_usd, self._ts(m), self.name)

    def news(self) -> list[NewsItem]:
        self._check("news")
        return list(self.news_items)

    def holders(self, symbol: str) -> HolderInfo:
        self._check("holders")
        m = self._m(symbol)
        return HolderInfo(symbol, m.top10_holder_pct, m.flagged_wallets, self._ts(m), self.name)

    def set_price(self, symbol: str, price: float) -> None:
        self.markets[symbol] = replace(self.markets[symbol], price=price)
