"""Demonstração em paper trading: python -m trading_agents [--state DIR]

Cenários simulados:
  GOOD   volume 5x, preço subindo, notícia boa, book comprador  -> deve executar
  NOISE  volume 3.2x com preço parado                           -> ANALYST: ruído
  STALE  sinal forte, mas dado com 5 min de atraso              -> SKEPTIC: veto
  RUG    sinal forte, top 10 carteiras com 85% + carteiras ruins -> SKEPTIC: veto
  DIVG   fonte secundária com preço 2% diferente               -> SKEPTIC: dados não batem
  NEWCOIN par novo sem histórico                                -> ANALYST: ruído
Depois: GOOD despenca até o stop (prejuízo registrado) e a corretora cai (HALT).
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from dataclasses import replace

from . import build_system
from .broker import PaperBroker
from .config import AnalystConfig, SystemConfig
from .data import NewsItem, SimMarket, SimulatedFeed


def scenario():
    markets = {
        "GOOD": SimMarket(price=100.0, volume_1h=500_000, price_change_1h_pct=2.5,
                          bid_depth_usd=900_000),
        "NOISE": SimMarket(price=10.0, volume_1h=320_000, price_change_1h_pct=0.1),
        "STALE": SimMarket(price=20.0, volume_1h=600_000, price_change_1h_pct=3.0,
                           data_lag_sec=300),
        "RUG": SimMarket(price=0.5, volume_1h=800_000, price_change_1h_pct=6.0,
                         top10_holder_pct=85, flagged_wallets=2),
        "DIVG": SimMarket(price=50.0, volume_1h=450_000, price_change_1h_pct=2.0),
        "NEWCOIN": SimMarket(price=1.0, volume_1h=50_000, avg_volume_1h=0),
    }
    news = [NewsItem("GOOD", "GOOD fecha parceria com grande exchange", 0.8, 0.9,
                     time.time(), "news_api")]
    primary = SimulatedFeed("feed_primario", markets, news)
    secondary_markets = {k: replace(v) for k, v in markets.items()}
    secondary_markets["DIVG"] = replace(secondary_markets["DIVG"], price=51.0)
    secondary = SimulatedFeed("feed_secundario", secondary_markets)
    return primary, secondary


def show(title, rep):
    print(f"\n=== {title} ===")
    for k, v in rep.__dict__.items():
        if v not in (0, False, "", []):
            print(f"  {k}: {v}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state_demo")
    args = ap.parse_args()
    shutil.rmtree(args.state, ignore_errors=True)

    cfg = SystemConfig(analyst=AnalystConfig(base_notional=3_000), state_dir=args.state)
    primary, secondary = scenario()
    broker = PaperBroker(primary, starting_equity=10_000)
    known = set(primary.list_pairs()) - {"NEWCOIN"}
    orch = build_system(cfg, primary, secondary, broker, known_pairs=known)

    show("Ciclo 1: varredura", orch.run_cycle())

    print("\n--- decisões registradas ---")
    for r in orch.ledger.read_all():
        p = r["payload"]
        if r["event"] == "THESIS_REJECTED":
            print(f"  [ANALYST] rejeitou {p['opportunity_id']}: {p['reason'][:110]}")
        elif r["event"] == "REVIEW" and p["vetoes"]:
            print(f"  [SKEPTIC] vetou: {' | '.join(p['vetoes'])[:160]}")
        elif r["event"] == "RISK_DECISION":
            print(f"  [RISK] {'APROVOU' if p['approved'] else 'bloqueou'}: {' | '.join(p['reasons'])[:160]}")
        elif r["event"] == "EXECUTION":
            print(f"  [EXECUTOR] {p['side']} {p['qty']} {p['symbol']} @ {p['price']:.4f} (stop {p['stop_order_id']})")

    # GOOD despenca até o stop
    for f in (primary, secondary):
        f.set_price("GOOD", 95.0)
    show("Ciclo 2: GOOD caiu para 95 (stop)", orch.run_cycle())
    print("  resumo do ledger:", orch.ledger.summary())

    # corretora fora do ar
    broker.fail = True
    show("Ciclo 3: corretora caiu", orch.run_cycle())
    broker.fail = False
    show("Ciclo 4: tentativa após HALT", orch.run_cycle())

    ok, msg = orch.ledger.verify_chain()
    print(f"\nIntegridade do ledger: {ok} ({msg}) | {len(orch.ledger.read_all())} registros em {orch.ledger.path}")


if __name__ == "__main__":
    main()
