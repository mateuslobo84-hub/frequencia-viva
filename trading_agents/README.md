# trading_agents: robô de trading com papéis separados

Python 3.10+, só biblioteca padrão. **Vem apenas em modo paper (simulado).**

## Papéis

| Agente | Faz | Não pode |
|---|---|---|
| **SCOUT** | Detecta volume anormal, pares novos, mudança de liquidez, notícias | Analisar a fundo, aprovar, executar |
| **ANALYST** | Separa sinal de ruído (score de confiança), define entrada, stop e **quando a tese deixa de valer** | Aprovar a própria tese |
| **SKEPTIC** | Busca os dados **de novo, em 2 fontes** e veta: sinal velho, pouca evidência, fontes divergentes, spread/profundidade ruim, carteiras concentradas/sinalizadas, confiança alta sem catalisador, notícia contrária | Aprovar sozinho (só libera ou veta) |
| **RISK** | Limites: risco por trade, tamanho máx., exposição total, nº de posições, perda diária, drawdown, cooldown pós-saída. **Assina** a ordem (HMAC) | Aumentar a quantidade pedida (invariante com `assert`) |
| **EXECUTOR** | Executa exatamente a ordem assinada e coloca o stop | Mudar ativo, lado, quantidade ou stop. Se o preço fugiu, recusa, não ajusta |
| **LOGGER** | Ledger append-only com cadeia SHA-256 | Apagar. Não existe método de deletar; edição manual quebra a cadeia e o sistema se recusa a iniciar |

## Regras globais (aplicadas pelo orquestrador)

- **Ninguém aprova a própria ideia:** cada artefato carrega o autor; o orquestrador para se um papel aparecer fora do lugar ou se um objeto ocupar dois papéis.
- **Sem evidência, não negocia:** oportunidade sem evidência é descartada; tese com menos de N evidências é rejeitada.
- **Dados não batem, não negocia:** o SKEPTIC compara a fonte primária e a secundária.
- **Sem registro, não negocia:** `EXECUTION_INTENT` é gravado antes do envio e o EXECUTOR confere no ledger. Falhou a gravação → HALT.
- **Ferramenta quebrou → para:** uma tentativa, sem loop. Grava `state/HALTED`, que continua valendo depois de reiniciar. Só volta com `orch.resume("motivo")`.
- **Stop não entrou →** uma tentativa de zerar a posição e HALT.

## Rodar

```bash
python -m trading_agents                                   # demonstração com 6 cenários
python -m unittest discover -s trading_agents/tests -t .   # 48 testes (regras + Binance simulada + backtest)
```

## Backtest (antes de arriscar dinheiro)

```bash
python -m trading_agents.backtest              # 12 meses de velas de 5m reais, 10 ativos
python -m trading_agents.backtest --days 180 --symbols BTCUSDT,ETHUSDT
```

Baixa o histórico da Binance (cache em `data_cache/`), reproduz SCOUT + ANALYST + RISK
com taxa de 0,1% por lado e slippage, compara regras de saída e grava
`backtest_resultado.md`. Livro de ofertas, notícias e checagens do SKEPTIC não existem
no histórico de velas e ficam de fora.

## Binance

```bash
# 1) PAPER com dados reais da Binance (sem chave, sem dinheiro). Comece aqui.
python -m trading_agents.live --mode paper

# 2) Teste de ordens na TESTNET (dinheiro de mentira). Chaves em https://testnet.binance.vision
export BINANCE_TESTNET_API_KEY=...  BINANCE_TESTNET_API_SECRET=...
python -m trading_agents.live --mode check-testnet

# 3) DINHEIRO REAL
export BINANCE_API_KEY=...  BINANCE_API_SECRET=...
export BINANCE_LIVE_CONFIRM=SIM_ENTENDO_O_RISCO
python -m trading_agents.live --mode live --max-position-usd 50

# Depois de um HALT, investigue e libere:
python -m trading_agents.live --resume "o que aconteceu e por que é seguro voltar"
```

- **Chave da API:** habilite só *Spot Trading*, **nunca saque**, e restrinja ao IP da sua máquina.
- **Paper:** usa o espelho oficial de dados públicos da Binance (`data-api.binance.vision`) e só compra, igual ao spot. `--cycles N` para depois de N ciclos.
- **Segunda fonte:** OKX (pública) confere o preço da Binance. Símbolo que a OKX não lista é vetado.
- **Watchlist:** volume e liquidez são varridos nos símbolos de `--symbols` (padrão: 10 large caps). Pares listados depois que o robô ligou são detectados, mas o SKEPTIC veta por falta de dado de carteiras.
- **Spot:** só compra. Sinais de venda são bloqueados pelo RISK (não existe venda a descoberto).
- **Stop:** ordem `STOP_LOSS` na própria Binance, cobrindo a quantidade líquida (já descontada a taxa). Se o stop for cancelado ou sumir, o sistema para.
- **Capital considerado:** saldo em USDT + posições abertas pelo robô. Outras moedas da conta são ignoradas.
- **Notícias / on-chain:** não vêm da Binance. `BinanceData` aceita `news_source` e `holder_source` para plugar uma API.

## Para ligar em outra corretora

1. Implemente `MarketData` (`data.py`) para **duas fontes independentes** (ex.: duas corretoras via ccxt + API de notícias + API on-chain para holders).
2. Implemente `Broker` (`broker.py`) para a sua corretora. Qualquer erro deve virar `ToolFailure`.
3. Ajuste os limites em `config.py`.
4. Rode em paper por semanas e leia o ledger (`state/ledger.jsonl`, `Ledger.summary()`) antes de colocar dinheiro.

Os scores do ANALYST são heurísticos de exemplo. Valide com backtest antes de confiar neles.
