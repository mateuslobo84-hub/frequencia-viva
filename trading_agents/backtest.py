"""Backtest da estratégia do robô em velas reais de 5 minutos da Binance.

O que é reproduzido igual ao robô ao vivo:
- SCOUT: pico de volume = volume da última 1h / média por hora das 24h anteriores >= 3x.
- ANALYST: mesma pontuação (volume + direção do preço). Venda é descartada (conta spot).
- RISK: risco 0,5% do patrimônio por trade, no máx. 3 posições, exposição máx. 30%,
  perda diária 2% (para no dia), drawdown 10% (desliga de vez), cooldown de 1h por ativo,
  tamanho = menor entre pedido do analista, risco, 2000 USD e exposição livre.
- Custos: taxa 0,1% por lado + slippage.

O que NÃO dá para reproduzir só com velas:
- livro de ofertas (no robô só SOMA confiança, nunca tira) e oportunidades de liquidez;
- notícias e checagens do SKEPTIC (spread, divergência entre fontes, atraso). Nos 10 pares
  grandes da watchlist essas checagens quase sempre passam.

Uso:
    python -m trading_agents.backtest                 # 365 dias, watchlist padrão
    python -m trading_agents.backtest --days 180 --symbols BTCUSDT,ETHUSDT
"""
from __future__ import annotations

import argparse
import csv
import gzip
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import AnalystConfig, RiskConfig, ScoutConfig
from .exchanges.binance import PUBLIC_DATA, BinanceClient

FIVE_MIN_MS = 300_000
DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
                   "ADAUSDT", "DOGEUSDT", "LINKUSDT", "AVAXUSDT", "LTCUSDT"]

# vela: (open_time_ms, open, high, low, close, quote_volume)
Candle = tuple[int, float, float, float, float, float]


# ============================================================== dados
def fetch_klines(client: BinanceClient, symbol: str, start_ms: int, end_ms: int) -> list[Candle]:
    out: list[Candle] = []
    t = start_ms
    while t < end_ms:
        k = client.get("/api/v3/klines", {"symbol": symbol, "interval": "5m",
                                          "startTime": t, "endTime": end_ms - 1, "limit": 1000})
        if not k:
            break
        out.extend((int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[7]))
                   for x in k)
        t = int(k[-1][0]) + FIVE_MIN_MS
        time.sleep(0.05)   # gentil com o limite de peso da API
    return out


def load_candles(symbol: str, start_ms: int, end_ms: int, cache_dir: Path,
                 client: BinanceClient | None) -> list[Candle]:
    path = cache_dir / f"{symbol}_5m_{start_ms}_{end_ms}.csv.gz"
    if path.exists():
        with gzip.open(path, "rt") as f:
            return [(int(r[0]), *map(float, r[1:])) for r in csv.reader(f)]
    if client is None:
        raise SystemExit(f"sem cache para {symbol} e sem acesso à API")
    data = fetch_klines(client, symbol, start_ms, end_ms)
    cache_dir.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", newline="") as f:
        csv.writer(f).writerows(data)
    return data


# ============================================================== sinais (SCOUT + ANALYST)
@dataclass(frozen=True)
class Signal:
    symbol: str
    i: int              # índice da vela em que o sinal fechou; entrada na abertura da i+1
    ts: int
    ratio: float
    chg: float
    confidence: float


def analyst_confidence(ratio: float, chg: float) -> float:
    """Mesma pontuação do Analyst, sem notícia e sem bônus do book."""
    score = 0.30
    score += min(0.25, (ratio - 1) / 10) if ratio >= 2 else -0.10
    if chg > 0.3:
        score += 0.15
    elif chg < -0.3:
        score -= 0.20
    return max(0.0, min(1.0, round(score, 3)))


def find_signals(symbol: str, c: list[Candle], spike_ratio: float, min_conf: float) -> list[Signal]:
    """Avalia no fechamento de cada vela: última 1h (12 velas) vs média/h das 24h anteriores."""
    out: list[Signal] = []
    pre = [0.0]
    for x in c:
        pre.append(pre[-1] + x[5])
    for i in range(299, len(c) - 1):
        last = pre[i + 1] - pre[i - 11]
        prev = pre[i - 11] - pre[i - 299]          # 288 velas = 24h
        avg = prev / 24
        if avg <= 0:
            continue
        ratio = last / avg
        if ratio < spike_ratio:
            continue
        o, cl = c[i - 11][1], c[i][4]
        chg = (cl - o) / o * 100 if o else 0.0
        if chg < 0:          # SCOUT marcaria VENDA; conta spot não vende a descoberto
            continue
        conf = analyst_confidence(ratio, chg)
        if conf < min_conf:
            continue
        out.append(Signal(symbol, i, c[i][0], ratio, chg, conf))
    return out


def dedupe(signals: list[Signal], gap_candles: int = 12) -> list[Signal]:
    """Um sinal por 'evento': ignora repetições do mesmo ativo dentro de 1h."""
    out, last = [], {}
    for s in signals:
        if s.symbol in last and s.i - last[s.symbol] < gap_candles:
            last[s.symbol] = s.i
            continue
        last[s.symbol] = s.i
        out.append(s)
    return out


# ============================================================== regras de saída
@dataclass(frozen=True)
class ExitRule:
    name: str
    stop_pct: float
    target_pct: float | None = None
    max_hold_candles: int | None = None

    def describe(self) -> str:
        parts = [f"stop {self.stop_pct:g}%"]
        if self.target_pct:
            parts.append(f"alvo {self.target_pct:g}%")
        if self.max_hold_candles:
            parts.append(f"sai em {self.max_hold_candles * 5 / 60:g}h")
        if not self.target_pct and not self.max_hold_candles:
            parts.append("sem saída de lucro")
        return ", ".join(parts)


VARIANTS = [
    ExitRule("ATUAL (como o robô está)", 3.0),
    ExitRule("stop 3% + alvo 6%", 3.0, target_pct=6.0),
    ExitRule("stop 1.5% + alvo 3%", 1.5, target_pct=3.0),
    ExitRule("stop 3% + sai em 4h", 3.0, max_hold_candles=48),
    ExitRule("stop 3% + sai em 24h", 3.0, max_hold_candles=288),
]


@dataclass(frozen=True)
class Costs:
    fee: float = 0.001        # 0,1% por lado (taxa padrão Binance Spot)
    slip: float = 0.0002      # 2 bps por lado

    def buy_px(self, px: float) -> float:
        return px * (1 + self.slip)

    def sell_px(self, px: float) -> float:
        return px * (1 - self.slip)


def exit_on_candle(rule: ExitRule, k: Candle, entry: float, stop: float,
                   held: int) -> float | None:
    """Preço de saída nesta vela, ou None. Stop é checado antes do alvo (conservador)."""
    _, o, h, l, cl, _ = k
    if l <= stop:
        return min(o, stop)                       # abriu abaixo do stop = sai pior
    if rule.target_pct is not None:
        tgt = entry * (1 + rule.target_pct / 100)
        if h >= tgt:
            return max(o, tgt)
    if rule.max_hold_candles is not None and held >= rule.max_hold_candles:
        return cl
    return None


@dataclass
class TradeResult:
    symbol: str
    entry_ts: int
    exit_ts: int
    ret: float               # retorno líquido do trade (fração), já com taxas
    still_open: bool


def simulate_trade(c: list[Candle], s: Signal, rule: ExitRule, costs: Costs) -> TradeResult:
    j0 = s.i + 1
    entry = costs.buy_px(c[j0][1])
    stop = entry * (1 - rule.stop_pct / 100)
    cost = entry * (1 + costs.fee)
    for j in range(j0, len(c)):
        px = exit_on_candle(rule, c[j], entry, stop, j - j0 + 1)
        if px is not None:
            return TradeResult(s.symbol, c[j0][0], c[j][0],
                               costs.sell_px(px) * (1 - costs.fee) / cost - 1, False)
    px = c[-1][4]
    return TradeResult(s.symbol, c[j0][0], c[-1][0],
                       costs.sell_px(px) * (1 - costs.fee) / cost - 1, True)


# ============================================================== carteira (com o RISK)
@dataclass
class Pos:
    symbol: str
    qty: float
    entry: float
    stop: float
    j0: int
    entry_ts: int


@dataclass
class PortfolioResult:
    rule: ExitRule
    start_equity: float
    final_equity: float
    trades: list[float]          # PnL em USD por trade fechado
    max_dd_pct: float
    halted_at: int | None
    fees_paid: float
    blocked: dict[str, int]
    open_at_end: int


def run_portfolio(data: dict[str, list[Candle]], signals: list[Signal], rule: ExitRule,
                  rcfg: RiskConfig, acfg: AnalystConfig, costs: Costs,
                  equity0: float = 10_000.0, use_halt: bool = True) -> PortfolioResult:
    idx = {sym: {k[0]: n for n, k in enumerate(cs)} for sym, cs in data.items()}
    timeline = sorted({k[0] for cs in data.values() for k in cs})
    by_ts: dict[int, list[Signal]] = {}
    for s in signals:
        by_ts.setdefault(s.ts, []).append(s)

    cash = equity0
    positions: dict[str, Pos] = {}
    pending: list[tuple[Signal, float]] = []      # (sinal, qty aprovada)
    last_close: dict[str, int] = {}
    pnls: list[float] = []
    fees = 0.0
    peak_mtm, max_dd = equity0, 0.0
    risk_peak: float | None = None
    day, day_start = None, None
    halted_at = None
    blocked: dict[str, int] = {}
    last_px: dict[str, float] = {}

    def block(reason: str):
        blocked[reason] = blocked.get(reason, 0) + 1

    def equity() -> float:
        return cash + sum(p.qty * last_px.get(p.symbol, p.entry) for p in positions.values())

    for ts in timeline:
        # 1) entradas aprovadas no fechamento anterior: executa na abertura desta vela
        for s, qty in pending:
            n = idx[s.symbol].get(ts)
            if n is None or n != s.i + 1:
                continue
            fill = costs.buy_px(data[s.symbol][n][1])
            fee = qty * fill * costs.fee
            cash -= qty * fill + fee
            fees += fee
            positions[s.symbol] = Pos(s.symbol, qty, fill, fill * (1 - rule.stop_pct / 100), n, ts)
        pending = []

        # 2) saídas (stop / alvo / tempo) nesta vela
        for sym in list(positions):
            n = idx[sym].get(ts)
            if n is None:
                continue
            p = positions[sym]
            px = exit_on_candle(rule, data[sym][n], p.entry, p.stop, n - p.j0 + 1)
            if px is not None:
                sell = costs.sell_px(px)
                fee = p.qty * sell * costs.fee
                cash += p.qty * sell - fee
                fees += fee
                pnls.append(p.qty * sell - fee - p.qty * p.entry * (1 + costs.fee))
                last_close[sym] = ts
                del positions[sym]

        # 3) marca a mercado
        for sym, cs in data.items():
            n = idx[sym].get(ts)
            if n is not None:
                last_px[sym] = cs[n][4]
        eq = equity()
        peak_mtm = max(peak_mtm, eq)
        max_dd = max(max_dd, (peak_mtm - eq) / peak_mtm * 100)

        # 4) novos sinais no fechamento desta vela -> decisão do RISK
        for s in by_ts.get(ts, []):
            if halted_at is not None:
                block("sistema desligado (drawdown)")
                continue
            eq = equity()
            today = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            if day != today:
                day, day_start = today, eq
            risk_peak = max(risk_peak or eq, eq)
            if use_halt and (risk_peak - eq) / risk_peak * 100 >= rcfg.max_drawdown_pct:
                halted_at = ts
                block("sistema desligado (drawdown)")
                continue
            if (day_start - eq) / day_start * 100 >= rcfg.max_daily_loss_pct:
                block("perda diária")
                continue
            if len(positions) + len(pending) >= rcfg.max_open_positions:
                block("máx. posições")
                continue
            if s.symbol in last_close and (ts - last_close[s.symbol]) / 1000 < rcfg.cooldown_after_close_sec:
                block("cooldown")
                continue
            if s.symbol in positions or any(q[0].symbol == s.symbol for q in pending):
                block("já posicionado")
                continue
            ref = data[s.symbol][s.i][4]
            stop_dist = ref * rule.stop_pct / 100
            exposure = sum(p.qty * p.entry for p in positions.values()) + \
                sum(q * data[ps.symbol][ps.i][4] for ps, q in pending)
            qty = min(
                acfg.base_notional * s.confidence / ref,
                eq * rcfg.max_risk_per_trade_pct / 100 / stop_dist,
                rcfg.max_position_notional / ref,
                max(0.0, eq * rcfg.max_total_exposure_pct / 100 - exposure) / ref,
            )
            if qty * ref < rcfg.min_order_notional or qty * ref * 1.002 > cash:
                block("tamanho abaixo do mínimo / sem caixa")
                continue
            pending.append((s, qty))

    return PortfolioResult(rule, equity0, equity(), pnls, max_dd, halted_at, fees, blocked,
                           len(positions))


# ============================================================== estatística
def stats(rets: list[float]) -> dict:
    if not rets:
        return {"n": 0}
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gp, gl = sum(wins), -sum(losses)
    return {
        "n": len(rets),
        "win_rate": len(wins) / len(rets) * 100,
        "avg": statistics.fmean(rets),
        "avg_win": statistics.fmean(wins) if wins else 0.0,
        "avg_loss": statistics.fmean(losses) if losses else 0.0,
        "pf": gp / gl if gl > 0 else float("inf"),
        "total": sum(rets),
    }


def forward_returns(c: list[Candle], i: int, horizons: list[int], costs: Costs) -> list[float | None]:
    if i + 1 >= len(c):
        return [None] * len(horizons)
    entry = costs.buy_px(c[i + 1][1]) * (1 + costs.fee)
    out = []
    for h in horizons:
        j = i + h
        out.append(None if j >= len(c) else costs.sell_px(c[j][4]) * (1 - costs.fee) / entry - 1)
    return out


def fmt_ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%d/%m/%Y")


def pct(x: float) -> str:
    return f"{x * 100:+.2f}%"


# ============================================================== relatório
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Backtest da estratégia em velas reais de 5m")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--cache", default="data_cache")
    ap.add_argument("--data-url", default=PUBLIC_DATA)
    ap.add_argument("--equity", type=float, default=10_000.0)
    ap.add_argument("--report", default="backtest_resultado.md")
    args = ap.parse_args(argv)

    scfg, acfg, rcfg, costs = ScoutConfig(), AnalystConfig(), RiskConfig(), Costs()
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    end_ms = int(time.time() * 1000) // 86_400_000 * 86_400_000          # meia-noite UTC de hoje
    start_ms = end_ms - args.days * 86_400_000 - 300 * FIVE_MIN_MS       # + aquecimento de 25h
    client = BinanceClient(args.data_url)

    data: dict[str, list[Candle]] = {}
    for sym in symbols:
        print(f"carregando {sym}...", flush=True)
        data[sym] = load_candles(sym, start_ms, end_ms, Path(args.cache), client)
        print(f"  {len(data[sym])} velas", flush=True)

    first = min(cs[0][0] for cs in data.values())
    last = max(cs[-1][0] for cs in data.values())
    mid = first + (last - first) // 2

    L: list[str] = []
    w = L.append
    w("# Resultado do backtest\n")
    w(f"Período: **{fmt_ts(first)} a {fmt_ts(last)}** ({args.days} dias), velas de 5 min reais da Binance.  ")
    w(f"Ativos: {', '.join(s.replace('USDT', '') for s in symbols)}.  ")
    w(f"Capital inicial simulado: {args.equity:,.0f} USD. Custos: taxa {costs.fee * 100:g}% por lado + "
      f"slippage {costs.slip * 1e4:g} bps por lado.\n")

    # --- 1) existe vantagem no sinal?
    w("## 1. O sinal tem vantagem?\n")
    w("Retorno médio depois do sinal (já descontando taxas de ida e volta), comparado com "
      "comprar em qualquer momento aleatório nos mesmos ativos.\n")
    horizons = [12, 48, 288]
    w("| Gatilho de volume | Sinais | 1h depois | 4h depois | 24h depois |")
    w("|---|---|---|---|---|")
    base = [[] for _ in horizons]
    for sym, cs in data.items():
        for i in range(299, len(cs) - 1, 6):           # amostra a cada 30 min
            for k, r in enumerate(forward_returns(cs, i, horizons, costs)):
                if r is not None:
                    base[k].append(r)
    w("| Qualquer momento (referência) | — | " +
      " | ".join(pct(statistics.fmean(b)) for b in base) + " |")
    all_signals: dict[float, list[Signal]] = {}
    for ratio in (2.0, scfg.volume_spike_ratio, 5.0):
        sigs = []
        for sym, cs in data.items():
            sigs += dedupe(find_signals(sym, cs, ratio, acfg.min_confidence))
        sigs.sort(key=lambda s: s.ts)
        all_signals[ratio] = sigs
        fr = [[] for _ in horizons]
        for s in sigs:
            for k, r in enumerate(forward_returns(data[s.symbol], s.i, horizons, costs)):
                if r is not None:
                    fr[k].append(r)
        mark = " **(atual)**" if ratio == scfg.volume_spike_ratio else ""
        w(f"| Volume ≥ {ratio:g}x{mark} | {len(sigs)} | " +
          " | ".join(pct(statistics.fmean(f)) if f else "—" for f in fr) + " |")
    w("")

    # --- 2) trade a trade, por regra de saída
    sigs = all_signals[scfg.volume_spike_ratio]
    w("## 2. Cada sinal operado sozinho (sem limite de carteira)\n")
    w("| Regra de saída | Trades | Acerto | Ganho médio | Perda média | Resultado médio/trade | "
      "1º semestre | 2º semestre |")
    w("|---|---|---|---|---|---|---|---|")
    for rule in VARIANTS:
        res = [simulate_trade(data[s.symbol], s, rule, costs) for s in sigs]
        st = stats([r.ret for r in res])
        if not st["n"]:
            w(f"| {rule.name} | 0 | | | | | | |")
            continue
        h1 = stats([r.ret for r in res if r.entry_ts < mid])
        h2 = stats([r.ret for r in res if r.entry_ts >= mid])
        w(f"| {rule.name} | {st['n']} | {st['win_rate']:.0f}% | {pct(st['avg_win'])} | "
          f"{pct(st['avg_loss'])} | **{pct(st['avg'])}** | "
          f"{pct(h1['avg']) if h1['n'] else '—'} ({h1['n']}) | "
          f"{pct(h2['avg']) if h2['n'] else '—'} ({h2['n']}) |")
    w("")

    # --- 3) carteira completa com o RISK
    w(f"## 3. Carteira completa com as regras do RISK ({args.equity:,.0f} USD)\n")
    w("| Regra de saída | Patrimônio final | Retorno | Trades fechados | Acerto | "
      "Maior queda | Taxas pagas | Desligou por drawdown? |")
    w("|---|---|---|---|---|---|---|---|")
    port_results = []
    for rule in VARIANTS:
        pr = run_portfolio(data, sigs, rule, rcfg, acfg, costs, args.equity)
        port_results.append(pr)
        st = stats(pr.trades)
        ret = pr.final_equity / pr.start_equity - 1
        halted = f"sim, em {fmt_ts(pr.halted_at)}" if pr.halted_at else "não"
        extra = f" (+{pr.open_at_end} aberta)" if pr.open_at_end else ""
        w(f"| {rule.name} | {pr.final_equity:,.0f} USD | **{pct(ret)}** | {st['n']}{extra} | "
          f"{st.get('win_rate', 0):.0f}% | -{pr.max_dd_pct:.1f}% | {pr.fees_paid:,.0f} USD | {halted} |")
    w("")

    # --- 4) referência: só comprar e segurar
    w("## 4. Referência: comprar e segurar\n")
    w("| Estratégia | Retorno no período |")
    w("|---|---|")
    bh = {}
    for sym, cs in data.items():
        bh[sym] = cs[-1][4] / cs[299][4] - 1
    if "BTCUSDT" in bh:
        w(f"| Só BTC | {pct(bh['BTCUSDT'])} |")
    w(f"| Os {len(bh)} ativos em partes iguais | {pct(statistics.fmean(bh.values()))} |")
    w(f"| Deixar em USDT (parado) | +0.00% |")
    w("")

    report = "\n".join(L)
    Path(args.report).write_text(report + "\n", encoding="utf-8")
    print("\n" + report)
    print(f"\nRelatório salvo em {args.report}")
    for pr in port_results:
        if pr.blocked:
            print(f"[{pr.rule.name}] bloqueios do RISK: {pr.blocked}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
