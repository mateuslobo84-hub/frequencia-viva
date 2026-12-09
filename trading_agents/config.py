"""Parâmetros de cada agente. Ajuste aqui, não dentro do código dos agentes."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ScoutConfig:
    volume_spike_ratio: float = 3.0        # volume 1h / média 1h
    liquidity_change_pct: float = 40.0     # variação de profundidade do book
    min_news_relevance: float = 0.6


@dataclass(frozen=True)
class AnalystConfig:
    min_confidence: float = 0.60           # abaixo disso é ruído
    min_evidence: int = 2
    stop_distance_pct: float = 3.0         # stop padrão a X% da entrada
    thesis_ttl_sec: int = 15 * 60          # tese expira em 15 min
    base_notional: float = 1_000.0         # pedido inicial do analista (USD)


@dataclass(frozen=True)
class SkepticConfig:
    max_data_age_sec: int = 60             # dado mais velho que isso = desatualizado
    min_evidence: int = 2
    max_spread_bps: float = 30.0
    min_depth_multiple: float = 10.0       # profundidade (±1%) >= 10x o tamanho
    max_cross_source_divergence_bps: float = 25.0
    max_top10_holder_pct: float = 50.0     # concentração em carteiras
    max_flagged_wallets: int = 0           # carteiras sinalizadas (scam, mixer, dev dump)
    max_confidence_without_news: float = 0.85
    max_price_drift_bps: float = 50.0      # preço andou desde a análise = sinal velho
    # símbolos em que a checagem de carteiras é dispensada quando não há fonte on-chain
    holder_check_exempt: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RiskConfig:
    max_risk_per_trade_pct: float = 0.5    # % do patrimônio perdido se o stop bater
    max_position_notional: float = 2_000.0
    max_total_exposure_pct: float = 30.0
    max_open_positions: int = 3
    max_daily_loss_pct: float = 2.0        # bateu, para de operar no dia
    max_drawdown_pct: float = 10.0         # bateu, desliga tudo (HALT)
    min_order_notional: float = 10.0
    max_slippage_bps: float = 20.0
    order_ttl_sec: int = 30
    cooldown_after_close_sec: int = 3600   # não reentra no ativo logo após fechar


@dataclass(frozen=True)
class SystemConfig:
    scout: ScoutConfig = field(default_factory=ScoutConfig)
    analyst: AnalystConfig = field(default_factory=AnalystConfig)
    skeptic: SkepticConfig = field(default_factory=SkepticConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    state_dir: str = "state"
