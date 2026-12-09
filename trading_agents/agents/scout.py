"""SCOUT: só encontra oportunidades. Não analisa a fundo, não aprova, não executa."""
from __future__ import annotations

from ..config import ScoutConfig
from ..data import MarketData
from ..models import Evidence, Opportunity, OpportunityKind, Role, Side


class Scout:
    role = Role.SCOUT

    def __init__(self, feed: MarketData, cfg: ScoutConfig,
                 known_pairs: set[str] | None = None):
        self.feed = feed
        self.cfg = cfg
        # None = primeira varredura só aprende a lista, não sinaliza tudo como "novo"
        self.known_pairs = set(known_pairs) if known_pairs is not None else None
        self._seen_news: set[tuple[str, str]] = set()

    def scan(self) -> list[Opportunity]:
        opps: list[Opportunity] = []
        pairs = self.feed.list_pairs()

        # 1) novos pares
        if self.known_pairs is not None:
            for sym in sorted(set(pairs) - self.known_pairs):
                q = self.feed.quote(sym)
                opps.append(Opportunity(
                    symbol=sym, kind=OpportunityKind.NEW_PAIR, side=Side.BUY,
                    evidence=(Evidence(q.source, "new_listing_price", q.last, q.ts),),
                    note="par novo listado",
                ))
        self.known_pairs = set(pairs)

        for sym in pairs:
            # 2) volume anormal
            v = self.feed.volume_stats(sym)
            if v.avg_volume_1h > 0:
                ratio = v.volume_1h / v.avg_volume_1h
                if ratio >= self.cfg.volume_spike_ratio:
                    side = Side.BUY if v.price_change_1h_pct >= 0 else Side.SELL
                    opps.append(Opportunity(
                        symbol=sym, kind=OpportunityKind.VOLUME_SPIKE, side=side,
                        evidence=(
                            Evidence(v.source, "volume_ratio_1h", round(ratio, 3), v.ts),
                            Evidence(v.source, "price_change_1h_pct", v.price_change_1h_pct, v.ts),
                        ),
                        note=f"volume {ratio:.1f}x a média",
                    ))

            # 3) mudança de liquidez
            d = self.feed.depth(sym)
            prev = d.prev_bid_depth_usd + d.prev_ask_depth_usd
            cur = d.bid_depth_usd + d.ask_depth_usd
            if prev > 0:
                chg = (cur - prev) / prev * 100
                if abs(chg) >= self.cfg.liquidity_change_pct:
                    # mais bid que ask = pressão compradora
                    side = Side.BUY if d.bid_depth_usd >= d.ask_depth_usd else Side.SELL
                    opps.append(Opportunity(
                        symbol=sym, kind=OpportunityKind.LIQUIDITY_SHIFT, side=side,
                        evidence=(
                            Evidence(d.source, "depth_change_pct", round(chg, 2), d.ts),
                            Evidence(d.source, "bid_ask_depth_ratio",
                                     round(d.bid_depth_usd / max(d.ask_depth_usd, 1e-9), 3), d.ts),
                        ),
                        note=f"liquidez mudou {chg:+.0f}%",
                    ))

        # 4) notícias
        for n in self.feed.news():
            key = (n.symbol, n.headline)
            if key in self._seen_news or n.relevance < self.cfg.min_news_relevance:
                continue
            self._seen_news.add(key)
            if n.symbol not in pairs or n.sentiment == 0:
                continue
            opps.append(Opportunity(
                symbol=n.symbol, kind=OpportunityKind.NEWS,
                side=Side.BUY if n.sentiment > 0 else Side.SELL,
                evidence=(
                    Evidence(n.source, "news_sentiment", n.sentiment, n.ts),
                    Evidence(n.source, "news_relevance", n.relevance, n.ts),
                ),
                note=n.headline,
            ))
        return opps
