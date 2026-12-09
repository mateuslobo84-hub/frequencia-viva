"""Sistema de trading multiagente com separação de papéis.

SCOUT encontra, ANALYST avalia, SKEPTIC tenta vetar, RISK dimensiona/bloqueia,
EXECUTOR executa só o aprovado, LOGGER registra tudo (append-only).
"""
from __future__ import annotations

from pathlib import Path

from .agents import Analyst, Executor, Risk, Scout, Skeptic
from .broker import Broker
from .config import SystemConfig
from .data import MarketData
from .ledger import Ledger
from .pipeline import Orchestrator


def build_system(cfg: SystemConfig, primary: MarketData, secondary: MarketData,
                 broker: Broker, known_pairs: set[str] | None = None) -> Orchestrator:
    state = Path(cfg.state_dir)
    ledger = Ledger(state / "ledger.jsonl")
    risk = Risk(broker, cfg.risk, last_close_ts=ledger.last_close_ts)
    return Orchestrator(
        scout=Scout(primary, cfg.scout, known_pairs),
        analyst=Analyst(primary, cfg.analyst),
        skeptic=Skeptic(primary, secondary, cfg.skeptic),
        risk=risk,
        executor=Executor(broker, primary, risk.verifier(), ledger.has),
        ledger=ledger, broker=broker, feed=primary, state_dir=state,
    )


__all__ = ["build_system", "SystemConfig", "Orchestrator", "Ledger"]
