"""LOGGER: registro append-only com cadeia de hashes.

- Não existe método de apagar ou editar. Operações com prejuízo ficam para sempre.
- Cada linha guarda o hash da anterior: qualquer edição/remoção manual no
  arquivo quebra a cadeia e `verify_chain()` acusa.
- Se a escrita falhar, levanta `LogFailure` e o orquestrador NÃO negocia.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from .models import Role

GENESIS = "0" * 64


class LogFailure(RuntimeError):
    pass


class Ledger:
    author = Role.LOGGER

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last_hash = GENESIS
        self._seq = 0
        self._index: set[tuple[str, str]] = set()
        self._last_close: dict[str, float] = {}
        if self.path.exists():
            ok, msg = self.verify_chain()
            if not ok:
                raise LogFailure(f"Ledger corrompido, recusando iniciar: {msg}")
            for rec in self.read_all():
                self._last_hash = rec["hash"]
                self._seq = rec["seq"]
                self._track(rec)

    # ---------------------------------------------------------------- escrita
    def append(self, event: str, actor: Role | str, payload: dict,
               ref: str | None = None) -> dict:
        actor = actor.value if isinstance(actor, Role) else str(actor)
        with self._lock:
            rec = {
                "seq": self._seq + 1,
                "ts": time.time(),
                "event": event,
                "actor": actor,
                "payload": payload,
                "ref": ref,
                "prev_hash": self._last_hash,
            }
            rec["hash"] = self._hash(rec)
            line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            except Exception as exc:  # disco cheio, permissão, etc.
                raise LogFailure(f"Falha ao gravar registro '{event}': {exc}") from exc
            self._last_hash = rec["hash"]
            self._seq = rec["seq"]
            self._track(rec)
            return rec

    def _track(self, rec: dict) -> None:
        if rec.get("ref"):
            self._index.add((rec["event"], rec["ref"]))
        if rec["event"] == "TRADE_CLOSED":
            self._last_close[rec["payload"]["symbol"]] = rec["ts"]

    def last_close_ts(self, symbol: str) -> float | None:
        return self._last_close.get(symbol)

    def has(self, event: str, ref: str) -> bool:
        """Consulta somente-leitura: este evento foi gravado para esta referência?"""
        return (event, ref) in self._index

    # ---------------------------------------------------------------- leitura
    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(l) for l in fh if l.strip()]

    def verify_chain(self) -> tuple[bool, str]:
        prev = GENESIS
        for i, rec in enumerate(self.read_all(), start=1):
            if rec.get("seq") != i:
                return False, f"sequência quebrada na linha {i}"
            if rec.get("prev_hash") != prev:
                return False, f"prev_hash não confere no seq {i}"
            body = {k: v for k, v in rec.items() if k != "hash"}
            if self._hash(body) != rec.get("hash"):
                return False, f"hash adulterado no seq {i}"
            prev = rec["hash"]
        return True, "ok"

    def outcomes(self) -> list[dict]:
        return [r["payload"] for r in self.read_all() if r["event"] == "TRADE_CLOSED"]

    def summary(self) -> dict:
        outs = self.outcomes()
        wins = [o for o in outs if o["pnl"] > 0]
        losses = [o for o in outs if o["pnl"] <= 0]
        return {
            "trades_closed": len(outs),
            "wins": len(wins),
            "losses": len(losses),
            "net_pnl": round(sum(o["pnl"] for o in outs), 2),
            "worst_trade": round(min((o["pnl"] for o in outs), default=0.0), 2),
        }

    @staticmethod
    def _hash(rec: dict) -> str:
        body = json.dumps(rec, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()
