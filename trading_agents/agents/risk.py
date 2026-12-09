"""RISK: limites de posição, stop e perda máxima.

Pode REDUZIR ou BLOQUEAR. Nunca aumenta além do que foi pedido.
Assina a ordem aprovada com HMAC; o EXECUTOR só aceita ordens com assinatura válida.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable

from ..broker import Broker
from ..config import RiskConfig
from ..models import ApprovedOrder, Review, RiskDecision, Role, Side, Thesis


def _floor(x: float, decimals: int = 6) -> float:
    f = 10 ** decimals
    return math.floor(x * f) / f


class Risk:
    role = Role.RISK

    def __init__(self, broker: Broker, cfg: RiskConfig, now=time.time,
                 signing_key: bytes | None = None,
                 last_close_ts: Callable[[str], float | None] = lambda _s: None):
        self.broker = broker
        self.last_close_ts = last_close_ts
        self.cfg = cfg
        self.now = now
        self.__key = signing_key or secrets.token_bytes(32)
        self.peak_equity: float | None = None
        self.day: str | None = None
        self.day_start_equity: float | None = None

    # ------------------------------------------------------------- assinatura
    def _sign(self, order: ApprovedOrder) -> str:
        return hmac.new(self.__key, order.signing_payload().encode(), hashlib.sha256).hexdigest()

    def verifier(self):
        """Entrega ao EXECUTOR só a capacidade de VERIFICAR, não de assinar."""
        key = self.__key

        def verify(order: ApprovedOrder) -> bool:
            exp = hmac.new(key, order.signing_payload().encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(exp, order.signature)
        return verify

    # ---------------------------------------------------------------- decisão
    def decide(self, t: Thesis, r: Review) -> RiskDecision:
        c = self.cfg
        entry = t.entry_price
        requested_qty = t.requested_notional / entry if entry > 0 else 0.0

        def reject(*reasons: str, halt: bool = False) -> RiskDecision:
            return RiskDecision(t.id, False, tuple(reasons), requested_qty, 0.0, halt=halt)

        # Governança: precisa ter passado pelo cético, e ninguém aprova a si mesmo
        if r.author is not Role.SKEPTIC or r.thesis_id != t.id:
            return reject("revisão do SKEPTIC ausente ou de outra tese")
        if not r.approved:
            return reject("vetado pelo SKEPTIC: " + " | ".join(r.vetoes))
        if t.author in (self.role, r.author):
            return reject("governança: autor da tese não pode ser revisor/aprovador")

        # Estado da conta
        equity = self.broker.equity()
        positions = self.broker.open_positions()
        today = datetime.fromtimestamp(self.now(), tz=timezone.utc).strftime("%Y-%m-%d")
        if self.day != today:
            self.day, self.day_start_equity = today, equity
        self.peak_equity = max(self.peak_equity or equity, equity)

        dd = (self.peak_equity - equity) / self.peak_equity * 100
        if dd >= c.max_drawdown_pct:
            return reject(f"drawdown {dd:.1f}% >= {c.max_drawdown_pct}%: desligando", halt=True)
        day_loss = (self.day_start_equity - equity) / self.day_start_equity * 100
        if day_loss >= c.max_daily_loss_pct:
            return reject(f"perda do dia {day_loss:.1f}% >= {c.max_daily_loss_pct}%: parado até amanhã")
        if len(positions) >= c.max_open_positions:
            return reject(f"{len(positions)} posições abertas (máx {c.max_open_positions})")
        closed_at = self.last_close_ts(t.symbol)
        if closed_at is not None and self.now() - closed_at < c.cooldown_after_close_sec:
            return reject(f"{t.symbol} fechou há {self.now() - closed_at:.0f}s: em cooldown")
        if any(p.symbol == t.symbol for p in positions):
            return reject(f"já existe posição em {t.symbol}")

        if t.side is Side.SELL and not self.broker.supports_short:
            return reject("conta spot não permite venda a descoberto")
        stop = self.broker.normalize_stop(t.symbol, t.stop_price, t.side)
        stop_dist = abs(entry - stop)
        if stop_dist <= 0 or (stop >= entry if t.side is Side.BUY else stop <= entry):
            return reject("sem stop-loss válido")

        exposure = sum(p.qty * p.entry_price for p in positions)
        caps = {
            "pedido do analista": requested_qty,
            "risco por trade": equity * c.max_risk_per_trade_pct / 100 / stop_dist,
            "tamanho máximo": c.max_position_notional / entry,
            "exposição total": max(0.0, equity * c.max_total_exposure_pct / 100 - exposure) / entry,
        }
        binding = min(caps, key=caps.get)
        qty = self.broker.normalize_qty(t.symbol, _floor(min(caps.values())))
        # Invariante: RISK nunca aumenta
        assert qty <= requested_qty + 1e-12, "RISK tentou aumentar a posição"

        if qty <= 0 or qty * entry < max(c.min_order_notional, self.broker.min_notional(t.symbol)):
            return reject(f"tamanho após limites ({qty * entry:.2f} USD) abaixo do mínimo; limite: {binding}")

        order = ApprovedOrder(
            thesis_id=t.id, symbol=t.symbol, side=t.side, qty=qty,
            stop_price=stop, reference_price=entry,
            max_slippage_bps=c.max_slippage_bps,
            expires_at=min(self.now() + c.order_ttl_sec, t.valid_until),
        )
        signed = replace(order, signature=self._sign(order))
        reasons = (f"aprovado; limite que mandou: {binding}",
                   f"pedido {requested_qty:.6g} -> aprovado {qty:.6g}",
                   f"perda máx. se stop bater: {qty * stop_dist:.2f} USD")
        return RiskDecision(t.id, True, reasons, requested_qty, qty, signed)
