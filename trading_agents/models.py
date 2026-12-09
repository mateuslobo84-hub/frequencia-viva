"""Artefatos trocados entre os agentes.

Todos são imutáveis (frozen). Cada artefato carrega `author`, o papel que o
produziu. O orquestrador usa isso para garantir que nenhum agente aprove a
própria ideia.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Role(str, Enum):
    SCOUT = "SCOUT"
    ANALYST = "ANALYST"
    SKEPTIC = "SKEPTIC"
    RISK = "RISK"
    EXECUTOR = "EXECUTOR"
    LOGGER = "LOGGER"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OpportunityKind(str, Enum):
    VOLUME_SPIKE = "volume_spike"
    NEW_PAIR = "new_pair"
    LIQUIDITY_SHIFT = "liquidity_shift"
    NEWS = "news"


@dataclass(frozen=True)
class Evidence:
    source: str          # de onde veio o dado (ex.: "feed_primario")
    metric: str          # ex.: "volume_ratio_1h"
    value: float
    observed_at: float   # epoch (s) em que o dado foi observado na fonte


@dataclass(frozen=True)
class Opportunity:
    """Produzida pelo SCOUT. Não é ordem, não é aprovação: só um alerta."""
    symbol: str
    kind: OpportunityKind
    side: Side
    evidence: tuple[Evidence, ...]
    note: str = ""
    id: str = field(default_factory=lambda: new_id("opp"))
    created_at: float = field(default_factory=time.time)
    author: Role = Role.SCOUT


@dataclass(frozen=True)
class Thesis:
    """Produzida pelo ANALYST. Precisa dizer quando a lógica deixa de valer."""
    opportunity_id: str
    symbol: str
    side: Side
    confidence: float            # 0..1
    entry_price: float
    stop_price: float            # nível que invalida a tese (vira stop-loss)
    invalidation: str            # descrição textual de quando a tese morre
    valid_until: float           # epoch: depois disso a tese expira
    requested_notional: float    # quanto o analista gostaria de alocar (USD)
    rationale: str
    evidence: tuple[Evidence, ...]
    id: str = field(default_factory=lambda: new_id("thesis"))
    created_at: float = field(default_factory=time.time)
    author: Role = Role.ANALYST


@dataclass(frozen=True)
class Review:
    """Produzida pelo SKEPTIC. Qualquer veto derruba a operação."""
    thesis_id: str
    vetoes: tuple[str, ...]
    checks_passed: tuple[str, ...]
    id: str = field(default_factory=lambda: new_id("review"))
    created_at: float = field(default_factory=time.time)
    author: Role = Role.SKEPTIC

    @property
    def approved(self) -> bool:
        return not self.vetoes


@dataclass(frozen=True)
class ApprovedOrder:
    """Produzida pelo RISK e assinada. O EXECUTOR não pode alterar nada."""
    thesis_id: str
    symbol: str
    side: Side
    qty: float
    stop_price: float
    reference_price: float
    max_slippage_bps: float
    expires_at: float
    signature: str = ""
    id: str = field(default_factory=lambda: new_id("order"))
    approved_at: float = field(default_factory=time.time)
    author: Role = Role.RISK

    def signing_payload(self) -> str:
        """Campos que, se mudarem, invalidam a assinatura."""
        return "|".join([
            self.id, self.thesis_id, self.symbol, self.side.value,
            repr(self.qty), repr(self.stop_price), repr(self.reference_price),
            repr(self.max_slippage_bps), repr(self.expires_at),
        ])


@dataclass(frozen=True)
class RiskDecision:
    thesis_id: str
    approved: bool
    reasons: tuple[str, ...]
    requested_qty: float
    approved_qty: float
    order: ApprovedOrder | None = None
    halt: bool = False            # True = limite grave (drawdown): desligar o sistema
    author: Role = Role.RISK


@dataclass(frozen=True)
class Fill:
    order_id: str
    symbol: str
    side: Side
    qty: float
    price: float
    stop_order_id: str
    filled_at: float = field(default_factory=time.time)
    author: Role = Role.EXECUTOR


@dataclass(frozen=True)
class TradeOutcome:
    order_id: str
    symbol: str
    side: Side
    qty: float
    entry_price: float
    exit_price: float
    pnl: float
    reason: str               # "stop_loss", "invalidation", "manual", ...
    closed_at: float = field(default_factory=time.time)


def to_dict(obj) -> dict:
    """Serializa dataclasses/enum para JSON."""
    def conv(v):
        if isinstance(v, Enum):
            return v.value
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [conv(x) for x in v]
        return v
    return conv(asdict(obj))
