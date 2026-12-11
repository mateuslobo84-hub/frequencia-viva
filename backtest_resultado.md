# Resultado do backtest

Período: **09/12/2025 a 10/12/2026** (365 dias), velas de 5 min reais da Binance.  
Ativos: BTC, ETH, BNB, SOL, XRP, ADA, DOGE, LINK, AVAX, LTC.  
Capital inicial simulado: 10,000 USD. Custos: taxa 0.1% por lado + slippage 2 bps por lado.

## 1. O sinal tem vantagem?

Retorno médio depois do sinal (já descontando taxas de ida e volta), comparado com comprar em qualquer momento aleatório nos mesmos ativos.

| Gatilho de volume | Sinais | 1h depois | 4h depois | 24h depois |
|---|---|---|---|---|
| Qualquer momento (referência) | — | -0.25% | -0.27% | -0.42% |
| Volume ≥ 2x | 2851 | -0.26% | -0.27% | -0.21% |
| Volume ≥ 3x **(atual)** | 1916 | -0.27% | -0.27% | -0.18% |
| Volume ≥ 5x | 561 | -0.26% | -0.34% | -0.34% |

## 2. Cada sinal operado sozinho (sem limite de carteira)

| Regra de saída | Trades | Acerto | Ganho médio | Perda média | Resultado médio/trade | 1º semestre | 2º semestre |
|---|---|---|---|---|---|---|---|
| ATUAL (como o robô está) | 1916 | 0% | +0.00% | -3.21% | **-3.21%** | -3.21% (1008) | -3.21% (908) |
| stop 3% + alvo 6% | 1916 | 32% | +5.77% | -3.21% | **-0.37%** | -0.33% (1008) | -0.42% (908) |
| stop 1.5% + alvo 3% | 1916 | 31% | +2.77% | -1.72% | **-0.31%** | -0.29% (1008) | -0.33% (908) |
| stop 3% + sai em 4h | 1916 | 40% | +1.23% | -1.33% | **-0.29%** | -0.31% (1008) | -0.28% (908) |
| stop 3% + sai em 24h | 1916 | 39% | +2.64% | -2.24% | **-0.36%** | -0.44% (1008) | -0.27% (908) |

## 3. Carteira completa com as regras do RISK (10,000 USD)

| Regra de saída | Patrimônio final | Retorno | Trades fechados | Acerto | Maior queda | Taxas pagas | Desligou por drawdown? |
|---|---|---|---|---|---|---|---|
| ATUAL (como o robô está) | 8,941 USD | **-10.59%** | 48 | 0% | -10.8% | 65 USD | sim, em 04/06/2026 |
| stop 3% + alvo 6% | 8,966 USD | **-10.34%** | 103 | 19% | -10.5% | 139 USD | sim, em 19/02/2026 |
| stop 1.5% + alvo 3% | 8,999 USD | **-10.01%** | 795 | 34% | -10.3% | 1,078 USD | sim, em 09/11/2026 |
| stop 3% + sai em 4h | 8,992 USD | **-10.08%** | 232 | 36% | -10.2% | 314 USD | sim, em 19/02/2026 |
| stop 3% + sai em 24h | 8,992 USD | **-10.08%** | 133 | 33% | -10.3% | 180 USD | sim, em 04/02/2026 |

## 4. Referência: comprar e segurar

| Estratégia | Retorno no período |
|---|---|
| Só BTC | -49.01% |
| Os 10 ativos em partes iguais | -58.19% |
| Deixar em USDT (parado) | +0.00% |

