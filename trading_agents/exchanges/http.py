"""Transporte HTTP mínimo (stdlib). Uma tentativa por chamada, sem retry:
se falhar, vira ToolFailure e o sistema para."""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Protocol

from ..data import ToolFailure


class Transport(Protocol):
    def request(self, method: str, url: str, headers: dict[str, str]) -> tuple[int, str]: ...


class UrllibTransport:
    def __init__(self, timeout: float = 10.0):
        self.timeout = timeout
        self.ctx = ssl.create_default_context()

    def request(self, method, url, headers):
        # Algumas APIs (ex.: OKX atrás do Cloudflare) recusam o User-Agent padrão do Python
        headers = {"User-Agent": "trading-agents/1.0", "Accept": "application/json", **headers}
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:   # 4xx/5xx: devolve o corpo para ler o erro
            return e.code, e.read().decode(errors="replace")
        except Exception as e:                # timeout, DNS, TLS, conexão
            raise ToolFailure(f"{method} {url.split('?')[0]}: {type(e).__name__}: {e}") from e


def parse_json(status: int, body: str, where: str):
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise ToolFailure(f"{where}: resposta não é JSON (HTTP {status}): {body[:200]}") from e
