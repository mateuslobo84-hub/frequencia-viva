"""ANALYST: decide se o sinal é confiável ou ruído e diz quando a tese morre.

Não aprova nada. Só produz uma Tese (ou rejeita como ruído).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from ..config import AnalystConfig
from ..data import MarketData
from ..models import Evidence, Opportunity, OpportunityKind, Role, Side, Thesis


class Analyst:
    role = Role.ANALYST

    def __init__(self, feed: MarketData, cfg: AnalystConfig, now=time.time):
        self.feed = feed
        self.cfg = cfg
        self.now = now

    def analyze(self, opp: Opportunity) -> tuple[Thesis | None, str]:
        if opp.author is self.role:
            return None, "governança: analista não avalia ideia própria"

        sym, side = opp.symbol, opp.side
        q = self.feed.quote(sym)
        v = self.feed.volume_stats(sym)
        d = self.feed.depth(sym)
        news = [n for n in self.feed.news() if n.symbol == sym]

        evidence: list[Evidence] = list(opp.evidence)
        score = 0.30
        notes: list[str] = [f"origem: {opp.kind.value}"]

        # Confirmação 1: volume acima do normal
        ratio = v.volume_1h / v.avg_volume_1h if v.avg_volume_1h else 0.0
        evidence.append(Evidence(v.source, "volume_ratio_1h", round(ratio, 3), v.ts))
        if ratio >= 2:
            score += min(0.25, (ratio - 1) / 10)
            notes.append(f"volume {ratio:.1f}x confirma interesse")
        elif opp.kind is not OpportunityKind.NEW_PAIR:
            score -= 0.10
            notes.append("volume normal: sem confirmação")

        # Confirmação 2: preço andando na direção do sinal
        evidence.append(Evidence(v.source, "price_change_1h_pct", v.price_change_1h_pct, v.ts))
        aligned = (v.price_change_1h_pct > 0.3 and side is Side.BUY) or \
                  (v.price_change_1h_pct < -0.3 and side is Side.SELL)
        against = (v.price_change_1h_pct < -0.3 and side is Side.BUY) or \
                  (v.price_change_1h_pct > 0.3 and side is Side.SELL)
        if aligned:
            score += 0.15
            notes.append("preço alinhado ao sinal")
        elif against:
            score -= 0.20
            notes.append("preço contra o sinal")

        # Confirmação 3: notícia no mesmo sentido
        for n in news:
            evidence.append(Evidence(n.source, "news_sentiment", n.sentiment, n.ts))
            if (n.sentiment > 0) == (side is Side.BUY):
                score += 0.15 * n.relevance
                notes.append("notícia confirma")
            else:
                score -= 0.30 * n.relevance
                notes.append("notícia contradiz")

        # Confirmação 4: livro sustentando o lado
        buy_pressure = d.bid_depth_usd / max(d.ask_depth_usd, 1e-9)
        evidence.append(Evidence(d.source, "bid_ask_depth_ratio", round(buy_pressure, 3), d.ts))
        if (side is Side.BUY and buy_pressure > 1.2) or (side is Side.SELL and buy_pressure < 0.8):
            score += 0.10
            notes.append("book sustenta o lado")

        confidence = max(0.0, min(1.0, round(score, 3)))
        if confidence < self.cfg.min_confidence:
            return None, f"ruído: confiança {confidence:.2f} < {self.cfg.min_confidence} ({'; '.join(notes)})"
        if len(evidence) < self.cfg.min_evidence:
            return None, "evidência insuficiente"

        entry = q.ask if side is Side.BUY else q.bid
        k = self.cfg.stop_distance_pct / 100
        stop = entry * (1 - k) if side is Side.BUY else entry * (1 + k)
        valid_until = self.now() + self.cfg.thesis_ttl_sec
        hhmm = datetime.fromtimestamp(valid_until, tz=timezone.utc).strftime("%H:%M UTC")
        cmp = "<" if side is Side.BUY else ">"
        invalidation = (
            f"Tese inválida se: preço {cmp} {stop:.6g}; OU volume voltar a < 1.5x a média; "
            f"OU surgir notícia contrária; OU não entrar até {hhmm}."
        )
        # pede mais quanto maior a confiança, mas quem decide o tamanho é o RISK
        notional = round(self.cfg.base_notional * confidence, 2)

        return Thesis(
            opportunity_id=opp.id, symbol=sym, side=side, confidence=confidence,
            entry_price=entry, stop_price=stop, invalidation=invalidation,
            valid_until=valid_until, requested_notional=notional,
            rationale="; ".join(notes), evidence=tuple(evidence),
        ), "ok"
