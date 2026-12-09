"""Orquestrador: liga os agentes na ordem e aplica as regras do sistema.

SCOUT -> ANALYST -> SKEPTIC -> RISK -> EXECUTOR, com o LOGGER registrando tudo.

Regras globais:
- Nenhum agente aprova a própria ideia (checado pela autoria de cada artefato).
- Sem evidência, não negocia. Dados não batem, não negocia.
- Sem registro, não negocia (o registro vem ANTES da ordem).
- Ferramenta quebrou: para (HALT persistente), sem retry em loop.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .agents import Analyst, ExecutionRefused, Executor, Risk, Scout, Skeptic
from .broker import PaperBroker
from .data import MarketData, ToolFailure
from .ledger import Ledger, LogFailure
from .models import Role, Side, TradeOutcome, to_dict


class GovernanceError(RuntimeError):
    """Violação de separação de papéis (ex.: agente aprovando a si mesmo)."""


@dataclass
class CycleReport:
    opportunities: int = 0
    theses: int = 0
    vetoed: int = 0
    risk_rejected: int = 0
    executed: int = 0
    refused: int = 0
    closed: int = 0
    halted: bool = False
    halt_reason: str = ""
    notes: list[str] = field(default_factory=list)


class Orchestrator:
    def __init__(self, *, scout: Scout, analyst: Analyst, skeptic: Skeptic, risk: Risk,
                 executor: Executor, ledger: Ledger, broker, feed: MarketData,
                 state_dir: str | Path, now=time.time):
        agents = [scout, analyst, skeptic, risk, executor]
        if len({id(a) for a in agents}) != len(agents):
            raise GovernanceError("um mesmo objeto não pode ocupar dois papéis")
        expected = [Role.SCOUT, Role.ANALYST, Role.SKEPTIC, Role.RISK, Role.EXECUTOR]
        if [a.role for a in agents] != expected:
            raise GovernanceError("papéis trocados na montagem do pipeline")
        self.scout, self.analyst, self.skeptic = scout, analyst, skeptic
        self.risk, self.executor = risk, executor
        self.ledger, self.broker, self.feed = ledger, broker, feed
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.halt_file = self.state_dir / "HALTED"
        self.now = now

    # ------------------------------------------------------------------ HALT
    @property
    def halted(self) -> bool:
        return self.halt_file.exists()

    def _halt(self, reason: str, report: CycleReport) -> CycleReport:
        report.halted, report.halt_reason = True, reason
        self.halt_file.write_text(json.dumps({"ts": self.now(), "reason": reason}, ensure_ascii=False))
        try:
            self.ledger.append("SYSTEM_HALTED", "ORCHESTRATOR", {"reason": reason})
        except LogFailure as exc:
            print(f"[HALT] {reason} | e o ledger também falhou: {exc}", file=sys.stderr)
        return report

    def resume(self, operator_note: str) -> None:
        """Só um humano retoma, depois de entender o que quebrou."""
        if not operator_note.strip():
            raise ValueError("explique por que está retomando")
        self.ledger.append("SYSTEM_RESUMED", "OPERATOR", {"note": operator_note})
        self.halt_file.unlink(missing_ok=True)

    # ------------------------------------------------------------ governança
    @staticmethod
    def _require(artifact, role: Role, upstream_author: Role | None = None) -> None:
        if artifact.author is not role:
            raise GovernanceError(f"esperava artefato de {role.value}, veio de {artifact.author}")
        if upstream_author is not None and artifact.author is upstream_author:
            raise GovernanceError(f"{role.value} tentou aprovar a própria ideia")

    # ----------------------------------------------------------------- ciclo
    def run_cycle(self) -> CycleReport:
        rep = CycleReport()
        if self.halted:
            rep.halted = True
            rep.halt_reason = json.loads(self.halt_file.read_text())["reason"]
            return rep
        log = self.ledger.append
        try:
            log("CYCLE_START", "ORCHESTRATOR", {"ts": self.now()})
            rep.closed = self._monitor_positions()

            for opp in self.scout.scan():
                rep.opportunities += 1
                self._require(opp, Role.SCOUT)
                if not opp.evidence:
                    log("OPPORTUNITY_DROPPED", Role.SCOUT, {"id": opp.id, "reason": "sem evidência"}, ref=opp.id)
                    continue
                log("OPPORTUNITY", Role.SCOUT, to_dict(opp), ref=opp.id)

                thesis, why = self.analyst.analyze(opp)
                if thesis is None:
                    log("THESIS_REJECTED", Role.ANALYST, {"opportunity_id": opp.id, "reason": why}, ref=opp.id)
                    continue
                self._require(thesis, Role.ANALYST, upstream_author=opp.author)
                rep.theses += 1
                log("THESIS", Role.ANALYST, to_dict(thesis), ref=thesis.id)

                review = self.skeptic.review(thesis)
                self._require(review, Role.SKEPTIC, upstream_author=thesis.author)
                log("REVIEW", Role.SKEPTIC, to_dict(review), ref=thesis.id)
                if not review.approved:
                    rep.vetoed += 1
                    continue

                decision = self.risk.decide(thesis, review)
                self._require(decision, Role.RISK, upstream_author=thesis.author)
                log("RISK_DECISION", Role.RISK, to_dict(decision), ref=thesis.id)
                if decision.halt:
                    return self._halt("RISK: " + "; ".join(decision.reasons), rep)
                if not decision.approved or decision.order is None:
                    rep.risk_rejected += 1
                    continue
                order = decision.order
                self._require(order, Role.RISK, upstream_author=thesis.author)

                # Sem registro, não negocia: a intenção é gravada antes do envio
                log("EXECUTION_INTENT", Role.EXECUTOR, to_dict(order), ref=order.id)
                try:
                    fill = self.executor.execute(order)
                except ExecutionRefused as exc:
                    rep.refused += 1
                    log("EXECUTION_REFUSED", Role.EXECUTOR, {"order_id": order.id, "reason": str(exc)}, ref=order.id)
                    continue
                self._require(fill, Role.EXECUTOR)
                rep.executed += 1
                log("EXECUTION", Role.EXECUTOR, to_dict(fill), ref=order.id)

        except LogFailure as exc:
            return self._halt(f"LOGGER falhou, sem registro não negocia: {exc}", rep)
        except ToolFailure as exc:
            return self._halt(f"ferramenta quebrou: {exc}", rep)
        except GovernanceError as exc:
            return self._halt(f"violação de governança: {exc}", rep)
        except Exception as exc:  # qualquer surpresa = parar, não improvisar
            return self._halt(f"erro inesperado ({type(exc).__name__}): {exc}", rep)
        return rep

    # ------------------------------------------------------- acompanhamento
    def _monitor_positions(self) -> int:
        """Fecha posições cujo stop foi atingido (no paper) e registra o resultado.
        Prejuízo é registrado igual a lucro; o ledger não apaga nada."""
        if not isinstance(self.broker, PaperBroker):
            return 0  # numa corretora real, o stop roda na própria corretora; aqui seria reconciliação
        closed = 0
        for p in list(self.broker.open_positions()):
            q = self.feed.quote(p.symbol)
            hit = (q.bid <= p.stop_price) if p.side is Side.BUY else (q.ask >= p.stop_price)
            if not hit:
                continue
            # stop vira ordem a mercado: executa no pior entre stop e preço atual
            exit_px = min(q.bid, p.stop_price) if p.side is Side.BUY else max(q.ask, p.stop_price)
            pnl = self.broker.close_position(p.order_id, exit_px)
            out = TradeOutcome(p.order_id, p.symbol, p.side, p.qty, p.entry_price,
                               exit_px, round(pnl, 2), "stop_loss")
            self.ledger.append("TRADE_CLOSED", Role.LOGGER, to_dict(out), ref=p.order_id)
            closed += 1
        return closed
