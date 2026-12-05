"""Acesso ao Supabase (PostgREST) para a coleta pela API. Mesmas regras de nova tentativa do repositório."""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests

from ..config import load_environment

CHUNK_SIZE = 200
PAGE_SIZE = 1000
MAX_ATTEMPTS = 6
REQUEST_TIMEOUT_SECONDS = 60
TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_logger = logging.getLogger("wedrop.scraper")


class SupabaseError(RuntimeError):
    pass


class SupabaseApi:
    def __init__(self, url: str, api_key: str, timeout: int = REQUEST_TIMEOUT_SECONDS):
        self.base_url = f"{url.rstrip('/')}/rest/v1"
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "apikey": api_key,
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
        )

    @classmethod
    def from_environment(cls) -> SupabaseApi:
        load_environment()
        url = os.environ.get("SUPABASE_URL", "").strip()
        key = (
            os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
            or os.environ.get("SUPABASE_KEY", "").strip()
        )
        if not url or not key:
            raise RuntimeError(
                "Supabase não configurado. Defina SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY "
                "no ambiente ou no arquivo .env."
            )
        return cls(url, key)

    def close(self) -> None:
        self.session.close()

    # ------------------------------------------------------------- requisições
    def _request(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        prefer: str | None = None,
    ) -> requests.Response:
        """Chamada com nova tentativa para falhas transitórias. Erros definitivos viram SupabaseError."""
        headers = {"Prefer": prefer} if prefer else {}
        failure = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self.session.request(
                    method,
                    f"{self.base_url}/{table}",
                    params=params,
                    json=body,
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.exceptions.RequestException as exc:
                failure = f"falha de conexão: {exc}"
            else:
                if response.ok:
                    return response
                if response.status_code not in TRANSIENT_STATUS_CODES:
                    raise SupabaseError(
                        f"Supabase rejeitou {method} em {table} (HTTP {response.status_code}): "
                        f"{response.text[:500]}"
                    )
                failure = f"HTTP {response.status_code}: {response.text[:300]}"
            if attempt == MAX_ATTEMPTS:
                raise SupabaseError(
                    f"Supabase indisponível para {method} em {table} após {MAX_ATTEMPTS} tentativas ({failure})."
                )
            _logger.warning("Falha temporária no Supabase (%s em %s, tentativa %s/%s): %s",
                            method, table, attempt, MAX_ATTEMPTS, failure)
            time.sleep(3 ** (attempt - 1))
        raise SupabaseError("inalcançável")  # pragma: no cover

    # ------------------------------------------------------------ verificações
    def missing_schema(self) -> list[str]:
        """Tabelas e colunas que a coleta pela API precisa e não existem ainda (lista vazia = ok)."""
        checks = {
            "wedrop_products": "product_id,available_quantity,api_updated_at,price_changed_at,first_seen_at",
            "wedrop_stock_events": "event_id,source,scraped_at",
            "wedrop_stock_snapshots": "observation_id",
            "product_stock_state": "product_id,last_stock,last_checked_at,sold_since_restock",
            "scrape_runs": "id,status,started_at",
            "scrape_errors": "id,product_id,error_type,resolved",
        }
        missing = []
        for table, select in checks.items():
            try:
                self._request("GET", table, params={"select": select, "limit": "0"})
            except SupabaseError as exc:
                missing.append(f"{table} ({str(exc)[:120]})")
        return missing

    # ------------------------------------------------------------------ leitura
    def fetch_all(self, table: str, select: str, order: str, filters: dict[str, str] | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        while True:
            params = {"select": select, "order": order, "limit": PAGE_SIZE, "offset": len(rows)}
            params.update(filters or {})
            page = self._request("GET", table, params=params).json()
            if not page:
                return rows
            rows.extend(page)

    def fetch_filtered(self, table: str, select: str, filters: dict[str, str]) -> list[dict[str, Any]]:
        return self._request("GET", table, params={"select": select, **filters}).json()

    # ----------------------------------------------------------------- gravação
    def upsert(self, table: str, rows: list[dict[str, Any]], on_conflict: str, ignore_duplicates: bool = False) -> None:
        """Upsert em blocos. ignore_duplicates=True equivale a ON CONFLICT DO NOTHING."""
        resolution = "ignore-duplicates" if ignore_duplicates else "merge-duplicates"
        for start in range(0, len(rows), CHUNK_SIZE):
            self._request(
                "POST",
                table,
                params={"on_conflict": on_conflict},
                body=rows[start : start + CHUNK_SIZE],
                prefer=f"resolution={resolution},return=minimal",
            )

    def patch(self, table: str, filters: dict[str, str], body: dict[str, Any]) -> None:
        self._request("PATCH", table, params=filters, body=body, prefer="return=minimal")

    def insert_many(self, table: str, rows: list[dict[str, Any]]) -> None:
        for start in range(0, len(rows), CHUNK_SIZE):
            self._request("POST", table, body=rows[start : start + CHUNK_SIZE], prefer="return=minimal")

    def insert(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        response = self._request("POST", table, body=[row], prefer="return=representation")
        data = response.json()
        return data[0] if isinstance(data, list) and data else {}

    def delete(self, table: str, filters: dict[str, str]) -> None:
        self._request("DELETE", table, params=filters, prefer="return=minimal")
