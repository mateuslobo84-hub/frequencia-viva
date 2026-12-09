"""OKX como SEGUNDA FONTE de preço (só leitura, pública, sem chave).

Serve para o SKEPTIC conferir se o preço da Binance bate com outra corretora.
"""
from __future__ import annotations

import time
from urllib.parse import urlencode

from ..data import Depth, HolderInfo, MarketData, NewsItem, NotCovered, Quote, ToolFailure, VolumeStats
from .http import Transport, UrllibTransport, parse_json

OKX_URL = "https://www.okx.com"


class OkxQuoteFeed(MarketData):
    name = "okx"

    def __init__(self, transport: Transport | None = None, quote_assets=("USDT", "USDC"),
                 base_url: str = OKX_URL):
        self.t = transport or UrllibTransport()
        self.quote_assets = quote_assets
        self.base_url = base_url

    def _inst(self, symbol: str) -> str:
        for qa in self.quote_assets:
            if symbol.endswith(qa) and len(symbol) > len(qa):
                return f"{symbol[:-len(qa)]}-{qa}"
        raise NotCovered(f"okx: não sei mapear {symbol}")

    def quote(self, symbol: str) -> Quote:
        inst = self._inst(symbol)
        url = f"{self.base_url}/api/v5/market/ticker?{urlencode({'instId': inst})}"
        status, body = self.t.request("GET", url, {})
        data = parse_json(status, body, "okx ticker")
        if status != 200:
            raise ToolFailure(f"okx HTTP {status}: {body[:200]}")
        if data.get("code") == "51001" or (data.get("code") == "0" and not data.get("data")):
            raise NotCovered(f"okx não lista {inst}")
        if data.get("code") != "0":
            raise ToolFailure(f"okx erro {data.get('code')}: {data.get('msg')}")
        d = data["data"][0]
        bid, ask = float(d["bidPx"] or 0), float(d["askPx"] or 0)
        if bid <= 0 or ask <= 0:
            raise NotCovered(f"okx sem book para {inst}")
        return Quote(symbol, bid, ask, float(d["last"]), int(d["ts"]) / 1000, self.name)

    # Esta fonte só confere preço. O resto não é coberto.
    def list_pairs(self) -> list[str]:
        raise NotCovered("okx feed só cobre cotação")

    def volume_stats(self, symbol: str) -> VolumeStats:
        raise NotCovered("okx feed só cobre cotação")

    def depth(self, symbol: str) -> Depth:
        raise NotCovered("okx feed só cobre cotação")

    def news(self) -> list[NewsItem]:
        return []

    def holders(self, symbol: str) -> HolderInfo:
        return HolderInfo(symbol, float("nan"), -1, time.time(), self.name)
