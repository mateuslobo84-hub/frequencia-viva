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
python -m unittest discover -s trading_agents/tests -t .   # 26 testes, um para cada regra
```

## Para ligar em mercado real

1. Implemente `MarketData` (`data.py`) para **duas fontes independentes** (ex.: duas corretoras via ccxt + API de notícias + API on-chain para holders).
2. Implemente `Broker` (`broker.py`) para a sua corretora. Qualquer erro deve virar `ToolFailure`.
3. Ajuste os limites em `config.py`.
4. Rode em paper por semanas e leia o ledger (`state/ledger.jsonl`, `Ledger.summary()`) antes de colocar dinheiro.

Os scores do ANALYST são heurísticos de exemplo. Valide com backtest antes de confiar neles.
