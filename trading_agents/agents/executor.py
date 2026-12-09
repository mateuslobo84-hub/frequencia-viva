"""EXECUTOR: só executa ordens aprovadas e assinadas pelo RISK.

Não escolhe ativo, direção, quantidade nem stop. Se qualquer coisa não bater
exatamente com o aprovado, recusa. Se a corretora falhar, para (sem loop).
"""
from __future__ import annotations

import time
from typing import Callable

from ..broker import Broker, Position
from ..data import MarketData, ToolFailure
from ..models import ApprovedOrder, Fill, Role, Side


class ExecutionRefused(RuntimeError):
    """Ordem recusada antes de ir para a corretora (nada foi enviado)."""


class Executor:
    role = Role.EXECUTOR

    def __init__(self, broker: Broker, feed: MarketData,
                 verify_signature: Callable[[ApprovedOrder], bool],
                 is_logged: Callable[[str, str], bool], now=time.time):
        self.broker = broker
        self.feed = feed
        self._verify = verify_signature
        self._is_logged = is_logged
        self.now = now
        self._executed: set[str] = set()

    def execute(self, order: ApprovedOrder) -> Fill:
        # ---- pré-checagens: nada foi enviado ainda
        if not isinstance(order, ApprovedOrder) or order.author is not Role.RISK:
            raise ExecutionRefused("ordem não veio do RISK")
        if not order.signature or not self._verify(order):
            raise ExecutionRefused("assinatura inválida: ordem alterada ou não aprovada")
        if not self._is_logged("EXECUTION_INTENT", order.id):
            raise ExecutionRefused("sem registro no ledger, não negocia")
        if self.now() > order.expires_at:
            raise ExecutionRefused("aprovação expirada")
        if order.id in self._executed or self.broker.has_order(order.id):
            raise ExecutionRefused("ordem já executada (idempotência)")

        q = self.feed.quote(order.symbol)
        px = q.ask if order.side is Side.BUY else q.bid
        slip = abs(px - order.reference_price) / order.reference_price * 10_000
        if slip > order.max_slippage_bps:
            raise ExecutionRefused(
                f"preço {px:.6g} fora da tolerância ({slip:.0f} bps > {order.max_slippage_bps}); "
                "executor não ajusta ordem, recusa")

        # ---- envio: exatamente o aprovado
        self._executed.add(order.id)
        ack = self.broker.market_order(order.id, order.symbol, order.side, order.qty)
        exit_side = Side.SELL if order.side is Side.BUY else Side.BUY
        if (ack.symbol, ack.side, ack.qty, ack.client_order_id) != \
                (order.symbol, order.side, order.qty, order.id):
            detail = ""
            if ack.qty > 0:  # execução parcial/diferente: posição sem stop, zera uma vez
                try:
                    self.broker.market_order(order.id + ":emergency", ack.symbol, exit_side, ack.qty)
                    detail = "; posição zerada em emergência"
                except Exception as exc2:
                    detail = f"; FALHA AO ZERAR, intervenção manual: {exc2}"
            raise ToolFailure(f"corretora devolveu algo diferente do aprovado: {ack}{detail}")

        try:
            stop_id = self.broker.stop_order(order.id, order.symbol, exit_side,
                                             order.qty, order.stop_price)
        except Exception as exc:
            # posição sem stop é inaceitável: uma única tentativa de zerar, depois para
            try:
                self.broker.market_order(order.id + ":emergency", order.symbol,
                                         exit_side, order.qty)
                detail = "posição zerada em emergência"
            except Exception as exc2:
                detail = f"FALHA AO ZERAR, intervenção manual: {exc2}"
            raise ToolFailure(f"stop-loss não foi colocado ({exc}); {detail}") from exc

        self.broker.register_position(Position(
            order_id=order.id, symbol=order.symbol, side=order.side, qty=order.qty,
            entry_price=ack.avg_price, stop_price=order.stop_price, stop_order_id=stop_id,
        ))
        return Fill(order.id, order.symbol, order.side, order.qty, ack.avg_price, stop_id)
