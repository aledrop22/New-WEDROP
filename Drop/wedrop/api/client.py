"""Cliente da API do WeDrop (v3): login por HTTP puro, catálogo, categorias, detalhe e histórico.

Não usa navegador. Cada chamada tem nova tentativa com espera crescente para tempo esgotado,
erro de conexão, 429 e 5xx. Um 401 faz um novo login (uma vez por chamada).
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import requests

from ..config import load_environment

API_BASE = "https://api.wedrop.com.br/v3/api"
DEFAULT_TIMEOUT_SECONDS = 20
CATALOG_PAGE_SIZE = 1000
CATEGORY_PAGE_SIZE = 100
RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

ERROR_SCRAPE = "scrape_error"
ERROR_TIMEOUT = "timeout"
ERROR_PARSE = "parse_error"


class ApiError(RuntimeError):
    """Falha de leitura da API. `kind` vira o tipo de erro gravado em scrape_errors."""

    def __init__(self, message: str, kind: str = ERROR_SCRAPE, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


class WeDropApi:
    """Sessão autenticada na API. Compartilhável entre threads (uma sessão HTTP por thread)."""

    def __init__(
        self,
        email: str,
        password: str,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        max_attempts: int = 5,
    ):
        self._email = email
        self._password = password
        self.timeout = timeout
        self.max_attempts = max_attempts
        self._token: str | None = None
        self._token_lock = threading.Lock()
        self.catalog_declared_total: int | None = None
        self._local = threading.local()

    @classmethod
    def from_environment(cls) -> WeDropApi:
        load_environment()
        email = os.environ.get("WEDROP_EMAIL", "").strip()
        password = os.environ.get("WEDROP_PASSWORD", "")
        if not email or not password:
            raise RuntimeError(
                "É necessário WEDROP_EMAIL e WEDROP_PASSWORD no arquivo .env ou nas variáveis de ambiente."
            )
        return cls(email, password)

    # ------------------------------------------------------------------ sessão
    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            self._local.session = session
        return session

    def login(self) -> None:
        """Troca e-mail e senha pelo token de acesso (Bearer)."""
        with self._token_lock:
            try:
                response = self._session().post(
                    f"{API_BASE}/auth",
                    json={"email": self._email, "password": self._password},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise ApiError(f"Falha de conexão no login: {exc}", kind=ERROR_SCRAPE) from exc
            if not response.ok:
                raise ApiError(f"Login recusado pelo WeDrop (HTTP {response.status_code}).", status=response.status_code)
            try:
                token = response.json().get("access_token")
            except ValueError as exc:
                raise ApiError("Resposta de login sem JSON.", kind=ERROR_PARSE) from exc
            if not token:
                raise ApiError("Login sem access_token.", kind=ERROR_PARSE)
            self._token = str(token)

    def _headers(self) -> dict[str, str]:
        if self._token is None:
            self.login()
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    # ------------------------------------------------------------- requisições
    def _send(self, path: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        relogged = False
        kind = ERROR_SCRAPE
        reason = ""
        for attempt in range(1, self.max_attempts + 1):
            try:
                response = self._session().get(
                    f"{API_BASE}{path}",
                    params=params,
                    headers=self._headers(),
                    timeout=timeout or self.timeout,
                )
            except requests.Timeout as exc:
                kind, reason = ERROR_TIMEOUT, f"tempo esgotado ({exc})"
            except requests.RequestException as exc:
                kind, reason = ERROR_SCRAPE, f"falha de conexão ({exc})"
            else:
                if response.status_code == 401 and not relogged:
                    relogged = True
                    self.login()
                    continue
                if response.status_code in RETRY_STATUS_CODES:
                    kind, reason = ERROR_SCRAPE, f"HTTP {response.status_code}"
                elif not response.ok:
                    raise ApiError(f"HTTP {response.status_code} em {path}", kind=ERROR_SCRAPE, status=response.status_code)
                else:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise ApiError(f"Resposta sem JSON em {path}", kind=ERROR_PARSE) from exc
            if attempt < self.max_attempts:
                time.sleep(min(2 ** (attempt - 1), 30))
        raise ApiError(f"{reason} em {path} após {self.max_attempts} tentativas", kind=kind)

    # ------------------------------------------------------------------ leituras
    def fetch_catalog(self) -> list[dict[str, Any]]:
        """Todos os produtos do catálogo (uma linha por produto, com saldo e carimbo de alteração)."""
        items: dict[str, dict[str, Any]] = {}
        offset = 0
        total: int | None = None
        while True:
            body = self._send("/catalog", {"limit": CATALOG_PAGE_SIZE, "offset": offset})
            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise ApiError("Catálogo sem a lista de resultados.", kind=ERROR_PARSE)
            results = body["results"]
            total = int(body.get("total") or 0)
            for item in results:
                items[str(item["id"])] = item
            offset += len(results)
            if not results or offset >= total:
                break
        # Verificado ao vivo: o total declarado pode ser maior que a lista devolvida (ex.: 5476 x 5464),
        # de forma estável e sem páginas repetidas. Por isso a diferença vira aviso, não erro.
        self.catalog_declared_total = total
        return list(items.values())

    def fetch_categories(self) -> list[dict[str, Any]]:
        """Árvore de categorias (com parentId). Com limit=100 vem a lista inteira."""
        categories: dict[str, dict[str, Any]] = {}
        offset = 0
        total = 0
        while True:
            body = self._send("/categories", {"limit": CATEGORY_PAGE_SIZE, "offset": offset})
            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise ApiError("Categorias sem a lista de resultados.", kind=ERROR_PARSE)
            results = body["results"]
            total = int(body.get("total") or 0)
            for category in results:
                categories[str(category["id"])] = category
            offset += len(results)
            if not results or offset >= total:
                break
        return list(categories.values())

    def fetch_detail(self, product_id: str, timeout: float | None = None) -> dict[str, Any]:
        """Detalhe do produto: descrição (extraInfo) e dados do fornecedor (CNPJ em employerNumber)."""
        body = self._send(f"/catalog/{product_id}", timeout=timeout)
        if not isinstance(body, dict):
            raise ApiError(f"Detalhe do produto {product_id} sem JSON de objeto.", kind=ERROR_PARSE)
        return body

    def fetch_stock_history(self, product_id: str, timeout: float | None = None) -> list[dict[str, Any]]:
        """Últimas movimentações do produto. O servidor devolve no máximo 10 (não há paginação)."""
        body = self._send(f"/products/{product_id}/stock-history", timeout=timeout)
        if not isinstance(body, list):
            raise ApiError(f"Histórico do produto {product_id} sem lista.", kind=ERROR_PARSE)
        return body
