"""SKEPTIC: procura motivos para vetar. Busca os dados de novo, por conta própria,
em vez de confiar no que o analista entregou. Um único veto derruba a operação.
"""
from __future__ import annotations

import math
import time

from ..config import SkepticConfig
from ..data import MarketData, NotCovered
from ..models import Review, Role, Side, Thesis


class Skeptic:
    role = Role.SKEPTIC

    def __init__(self, primary: MarketData, secondary: MarketData,
                 cfg: SkepticConfig, now=time.time):
        if primary is secondary:
            raise ValueError("SKEPTIC precisa de uma segunda fonte independente")
        self.primary = primary
        self.secondary = secondary
        self.cfg = cfg
        self.now = now

    def review(self, t: Thesis) -> Review:
        c = self.cfg
        now = self.now()
        vetoes: list[str] = []
        ok: list[str] = []

        def check(cond_ok: bool, name: str, veto_msg: str):
            (ok.append(name) if cond_ok else vetoes.append(veto_msg))

        # Governança
        check(t.author is Role.ANALYST and t.author is not self.role,
              "autoria", f"tese com autor inválido: {t.author}")

        # Estrutura da tese
        check(bool(t.invalidation.strip()), "invalidação definida",
              "analista não disse quando a tese deixa de valer")
        stop_ok = (t.stop_price < t.entry_price) if t.side is Side.BUY else (t.stop_price > t.entry_price)
        check(t.stop_price > 0 and stop_ok, "stop do lado certo",
              f"stop {t.stop_price} incoerente com {t.side.value} em {t.entry_price}")
        check(t.valid_until > now, "tese dentro da validade", "tese expirada")

        # Evidência
        check(len(t.evidence) >= c.min_evidence, "evidência mínima",
              f"só {len(t.evidence)} evidência(s); mínimo {c.min_evidence}")
        oldest = max((now - e.observed_at for e in t.evidence), default=float("inf"))
        check(oldest <= c.max_data_age_sec, "evidência fresca",
              f"sinal desatualizado: evidência com {oldest:.0f}s (máx {c.max_data_age_sec}s)")

        # Dados frescos, buscados agora, em duas fontes
        q1 = self.primary.quote(t.symbol)
        try:
            q2 = self.secondary.quote(t.symbol)
        except NotCovered as exc:
            q2 = None
            vetoes.append(f"sem segunda fonte para conferir o preço: {exc}")
        age = now - q1.ts
        check(age <= c.max_data_age_sec, "cotação fresca",
              f"cotação da fonte primária com {age:.0f}s de atraso")
        if q2 is not None:
            div = abs(q1.mid - q2.mid) / q1.mid * 10_000 if q1.mid else float("inf")
            check(div <= c.max_cross_source_divergence_bps, "fontes batem",
                  f"dados não batem: {q1.source}={q1.mid:.6g} vs {q2.source}={q2.mid:.6g} ({div:.0f} bps)")
        drift = abs(q1.mid - t.entry_price) / t.entry_price * 10_000
        check(drift <= c.max_price_drift_bps, "preço não fugiu",
              f"preço andou {drift:.0f} bps desde a análise: sinal velho")

        # Liquidez
        check(q1.spread_bps <= c.max_spread_bps, "spread ok",
              f"spread {q1.spread_bps:.0f} bps > {c.max_spread_bps}")
        d = self.primary.depth(t.symbol)
        side_depth = d.ask_depth_usd if t.side is Side.BUY else d.bid_depth_usd
        need = t.requested_notional * c.min_depth_multiple
        check(side_depth >= need, "profundidade ok",
              f"liquidez insuficiente: {side_depth:,.0f} USD no book, precisa {need:,.0f}")

        # Carteiras perigosas
        h = self.primary.holders(t.symbol)
        if math.isnan(h.top10_holder_pct) or h.flagged_wallets < 0:
            if t.symbol in c.holder_check_exempt:
                ok.append("carteiras: isento (large cap configurado)")
            else:
                vetoes.append("sem dado de carteiras para este ativo: não dá para descartar risco")
            h = None
        if h is not None:
            check(h.top10_holder_pct <= c.max_top10_holder_pct, "concentração ok",
                  f"top 10 carteiras têm {h.top10_holder_pct:.0f}% do supply")
            check(h.flagged_wallets <= c.max_flagged_wallets, "sem carteiras sinalizadas",
                  f"{h.flagged_wallets} carteira(s) perigosa(s) sinalizada(s)")

        # O que o analista pode ter deixado passar
        has_news = any(e.metric == "news_sentiment" for e in t.evidence)
        check(not (t.confidence > c.max_confidence_without_news and not has_news),
              "confiança proporcional",
              f"confiança {t.confidence:.2f} alta demais sem catalisador (notícia)")
        contra = [e for e in t.evidence if e.metric == "news_sentiment"
                  and (e.value > 0) != (t.side is Side.BUY)]
        check(not contra, "sem notícia contrária", "existe notícia contra a direção da tese")

        return Review(thesis_id=t.id, vetoes=tuple(vetoes), checks_passed=tuple(ok))
