"""Roda o sistema na Binance.

  python -m trading_agents.live --mode paper            # dados reais, ordens SIMULADAS (sem chave)
  python -m trading_agents.live --mode check-testnet    # testa ordens na TESTNET (dinheiro de mentira)
  python -m trading_agents.live --mode live             # DINHEIRO REAL

Chaves (nunca no código, nunca no chat):
  testnet: BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
  real:    BINANCE_API_KEY / BINANCE_API_SECRET  + BINANCE_LIVE_CONFIRM=SIM_ENTENDO_O_RISCO
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from . import build_system
from .broker import PaperBroker
from .config import RiskConfig, SkepticConfig, SystemConfig
from .data import ToolFailure
from .exchanges.binance import MAINNET, PUBLIC_DATA, TESTNET, BinanceBroker, BinanceClient, BinanceData
from .exchanges.okx import OkxQuoteFeed
from .models import Side, new_id

DEFAULT_WATCHLIST = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
                     "ADAUSDT", "DOGEUSDT", "LINKUSDT", "AVAXUSDT", "LTCUSDT"]
# Sem fonte on-chain configurada, só estas large caps dispensam a checagem de carteiras.
# Qualquer outro ativo (inclusive par novo) é vetado pelo SKEPTIC por falta de dado.
HOLDER_EXEMPT = frozenset(DEFAULT_WATCHLIST)
LIVE_CONFIRM = "SIM_ENTENDO_O_RISCO"


def env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit(f"Falta a variável de ambiente {name}.")
    return v


def build(args):
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    cfg = SystemConfig(
        skeptic=SkepticConfig(holder_check_exempt=HOLDER_EXEMPT),
        risk=RiskConfig(max_position_notional=args.max_position_usd),
        state_dir=args.state,
    )
    if args.mode == "live":
        if os.environ.get("BINANCE_LIVE_CONFIRM") != LIVE_CONFIRM:
            sys.exit(f"Modo real bloqueado. Defina BINANCE_LIVE_CONFIRM={LIVE_CONFIRM} se tem certeza.")
        client = BinanceClient(MAINNET, env("BINANCE_API_KEY"), env("BINANCE_API_SECRET"))
    else:
        client = BinanceClient(args.data_url)  # paper: só dados públicos, sem chave
    client.sync_time()
    data = BinanceData(client, symbols)
    okx = OkxQuoteFeed()
    if args.mode == "live":
        broker = BinanceBroker(client, data, state_file=os.path.join(args.state, "positions.json"))
    else:
        broker = PaperBroker(data, starting_equity=args.paper_equity)
        broker.supports_short = False  # paper espelha o spot: só compra
    return build_system(cfg, data, okx, broker), client


def run_loop(args):
    orch, client = build(args)
    mode = "DINHEIRO REAL" if args.mode == "live" else "PAPER (simulado)"
    print(f"[{mode}] {args.symbols} | ciclo a cada {args.interval}s | ledger: {orch.ledger.path}")
    last_sync = time.time()
    try:
        while True:
            if time.time() - last_sync > 3600:
                client.sync_time()
                last_sync = time.time()
            rep = orch.run_cycle()
            ts = time.strftime("%H:%M:%S")
            print(f"{ts} opp={rep.opportunities} teses={rep.theses} vetos={rep.vetoed} "
                  f"risk_bloq={rep.risk_rejected} exec={rep.executed} fechadas={rep.closed}")
            cycles = getattr(args, "_n", 0) + 1
            args._n = cycles
            if rep.halted:
                print(f"\n*** SISTEMA PARADO: {rep.halt_reason}")
                print("Investigue, depois retome com: python -m trading_agents.live --resume \"motivo\"")
                sys.exit(2)
            if args.cycles and cycles >= args.cycles:
                print("Ciclos concluídos. Resumo:", orch.ledger.summary())
                return
            time.sleep(args.interval)
    except KeyboardInterrupt:
        orch.ledger.append("OPERATOR_STOP", "OPERATOR", {"note": "Ctrl+C"})
        print("\nParado pelo operador. Resumo:", orch.ledger.summary())


def check_testnet(args):
    """Teste de encanamento na testnet: compra mínima, coloca stop, cancela e vende."""
    client = BinanceClient(TESTNET, env("BINANCE_TESTNET_API_KEY"), env("BINANCE_TESTNET_API_SECRET"))
    sym = args.symbols.split(",")[0].strip().upper()
    step = lambda msg: print(f"  - {msg}")
    print(f"Teste na TESTNET com {sym}")
    client.sync_time()
    step(f"relógio sincronizado (diferença {client.time_offset:+.2f}s)")
    data = BinanceData(client, [sym])
    broker = BinanceBroker(client, data)
    step(f"saldo USDT + posições: {broker.equity():,.2f}")
    q = data.quote(sym)
    step(f"cotação {sym}: bid {q.bid} / ask {q.ask}")
    notional = max(broker.min_notional(sym) * 1.5, 15.0)
    qty = broker.normalize_qty(sym, notional / q.ask)
    stop = broker.normalize_stop(sym, q.bid * 0.95, Side.BUY)
    cid = new_id("chk")
    ack = broker.market_order(cid, sym, Side.BUY, qty)
    step(f"compra a mercado: {ack.qty} @ {ack.avg_price:.2f} (pedido {qty})")
    try:
        sid = broker.stop_order(cid, sym, Side.SELL, ack.qty, stop)
        step(f"stop-loss colocado em {stop} (id {sid})")
        broker.cancel_stop(sym, cid)
        step("stop cancelado")
    finally:
        sell_qty = broker.normalize_qty(sym, broker._net_qty.get(cid, ack.qty))
        ack2 = broker.market_order(cid + ":close", sym, Side.SELL, sell_qty)
        step(f"venda a mercado: {ack2.qty} @ {ack2.avg_price:.2f}")
    print("OK: autenticação, filtros, ordem a mercado, stop e cancelamento funcionando.")


def main():
    ap = argparse.ArgumentParser(description="Robô multiagente na Binance")
    ap.add_argument("--mode", choices=["paper", "check-testnet", "live"], default="paper")
    ap.add_argument("--symbols", default=",".join(DEFAULT_WATCHLIST))
    ap.add_argument("--interval", type=int, default=60, help="segundos entre ciclos")
    ap.add_argument("--state", default="state_binance")
    ap.add_argument("--paper-equity", type=float, default=10_000)
    ap.add_argument("--max-position-usd", type=float, default=2_000)
    ap.add_argument("--data-url", default=PUBLIC_DATA,
                    help="URL de dados no modo paper (padrão: espelho público oficial da Binance)")
    ap.add_argument("--cycles", type=int, default=0, help="para depois de N ciclos (0 = sem fim)")
    ap.add_argument("--resume", metavar="MOTIVO", help="libera o sistema após um HALT")
    args = ap.parse_args()

    if args.resume:
        from .ledger import Ledger
        halt = os.path.join(args.state, "HALTED")
        Ledger(os.path.join(args.state, "ledger.jsonl")).append(
            "SYSTEM_RESUMED", "OPERATOR", {"note": args.resume})
        if os.path.exists(halt):
            os.remove(halt)
        print("Liberado. Rode de novo o modo desejado.")
        return
    try:
        if args.mode == "check-testnet":
            check_testnet(args)
        else:
            run_loop(args)
    except ToolFailure as exc:
        sys.exit(f"Falha de ferramenta, parado: {exc}")


if __name__ == "__main__":
    main()
