"""Coleta diária pela API: leitura do catálogo, histórico só dos produtos alterados,
reconciliação de saldo, reprocessamento das falhas depois da leitura completa e envio.

Fluxo (modo 'diaria'):
  1. trava local (OS) + trava remota (scrape_runs 'running' recente) + checagem de migração
  2. catálogo inteiro (6 chamadas) e categorias; produto alterado = saldo ou updatedAt mudou
  3. histórico só dos alterados (paralelo); gravação em lotes de 50 DURANTE a leitura
  4. falhas vão para uma fila; só depois da leitura completa elas são relidas (3 passadas)
  5. só depois de tudo: alertas de falha persistente são gravados em scrape_errors
Modo 'simular': faz as mesmas leituras e mostra o resultado; não grava nada.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import DATA_DIR
from ..lock import LOCK_FILE, CollectionLockedError, collection_lock
from ..logs import log_progress
from ..storage.fields import FIRST_SEEN_FIELD, PRICE_ALERT_FIELD
from .client import ApiError, WeDropApi
from .history import BRT, api_event_records, parse_api_datetime
from .mapping import map_product
from .reconciliation import OVERFLOW_ERROR, reconcile
from .supabase_io import SupabaseApi, SupabaseError

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_LOCKED = 2

BATCH_PRODUCTS = 50
READ_WORKERS = 8
RETRY_PASSES = 3
RETRY_WORKERS = (4, 2, 1)
RETRY_TIMEOUTS = (40, 60, 90)
RETRY_PAUSE_SECONDS = 15
STALE_RUN_MINUTES = 30
SNAPSHOT_RETENTION_DAYS = 7
MIGRATION_FILE = "supabase_migracao_api.sql"

PRODUCT_WRITE_FIELDS = (
    "product_id", "name", "category", "url", "sku", "ean", "price", "availability", "stock",
    "total_stock_count", "real_balance", "is_active", "supplier", "cnpj", "origin_state", "ncm",
    "weight", "height", "width", "length", "description", "number_sales",
    PRICE_ALERT_FIELD, FIRST_SEEN_FIELD, "available_quantity", "api_updated_at", "updated_at",
)


class RunBlockedError(RuntimeError):
    """Outra coleta está ativa (outra máquina ou processo com run recente)."""


def _now() -> datetime:
    return datetime.now(BRT)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _checkpoint_path(run_id: int) -> Path:
    return DATA_DIR / f"checkpoint_{run_id}.json"


def _load_checkpoint(run_id: int) -> set[str]:
    """Lê somente o checkpoint do run pedido; checkpoints de outros runs são ignorados."""
    path = _checkpoint_path(run_id)
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if int(data.get("run_id", -1)) != run_id:
        return set()
    return {str(pid) for pid in data.get("done", [])}


def _save_checkpoint(run_id: int, done: set[str]) -> None:
    path = _checkpoint_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps({"run_id": run_id, "done": sorted(done), "updated_at": _iso(_now())}), encoding="utf-8")
    os.replace(temp, path)


def _parse_stored(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return parse_api_datetime(text)
    except ValueError:
        return None


def _same_instant(stored: str | None, api_value: str | None) -> bool:
    a, b = _parse_stored(stored), _parse_stored(api_value)
    return a is not None and b is not None and a == b


class _Summary:
    def __init__(self) -> None:
        self.catalog_total = 0
        self.changed = 0
        self.unchanged = 0
        self.processed = 0
        self.failed_first_pass = 0
        self.recovered_on_retry = 0
        self.resolved_errors = 0
        self.still_failing: list[dict[str, Any]] = []
        self.reconciled_sales = 0
        self.reconciled_restocks = 0
        self.restock_products = 0
        self.overflow_alerts = 0
        self.mismatch_alerts = 0
        self.timings: dict[str, float] = {}


class _Collection:
    """Estado de uma execução. Em simulação (dry_run) nenhuma gravação acontece."""

    def __init__(self, sb: SupabaseApi, api: WeDropApi, run_id: int | None, dry_run: bool, done: set[str]):
        self.sb = sb
        self.api = api
        self.run_id = run_id
        self.dry_run = dry_run
        self.done: set[str] = set(done)
        self.summary = _Summary()
        self.prev_products: dict[str, dict[str, Any]] = {}
        self.prev_states: dict[str, dict[str, Any]] = {}
        self.open_errors: dict[str, list[dict[str, Any]]] = {}
        self.categories: dict[str, dict[str, Any]] = {}
        self.supplier_cnpj: dict[str, str] = {}
        self.pending_resolve: set[str] = set()
        self._batch_products: list[dict[str, Any]] = []
        self._batch_states: list[dict[str, Any]] = []
        self._batch_events: dict[str, dict[str, Any]] = {}
        self._batch_snapshots: list[dict[str, Any]] = []
        self._batch_alerts: list[dict[str, Any]] = []
        self._batch_pids: list[str] = []

    # --------------------------------------------------------------- leitura
    def load_remote_state(self) -> None:
        self.prev_products = {
            str(row["product_id"]): row
            for row in self.sb.fetch_all(
                "wedrop_products", "product_id,price,description,cnpj,first_seen_at,price_changed_at", "product_id.asc"
            )
        }
        self.prev_states = {
            str(row["product_id"]): row
            for row in self.sb.fetch_all("product_stock_state", "*", "product_id.asc")
        }
        for row in self.sb.fetch_all(
            "scrape_errors", "id,product_id,error_type,attempts,run_id", "id.asc", {"resolved": "eq.false"}
        ):
            if row.get("product_id"):
                self.open_errors.setdefault(str(row["product_id"]), []).append(row)

    def classify(self, catalog: list[dict[str, Any]], limit: int | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        changed, unchanged = [], []
        items = catalog[:limit] if limit else catalog
        for item in items:
            pid = str(item["id"])
            if pid in self.done:
                continue
            state = self.prev_states.get(pid)
            is_changed = (
                state is None
                or int(state.get("last_stock") or 0) != int(item.get("availableQuantity") or 0)
                or not _same_instant(state.get("last_api_updated_at"), item.get("updatedAt"))
            )
            (changed if is_changed else unchanged).append(item)
        return changed, unchanged

    def needs_description(self, pid: str) -> bool:
        previous = self.prev_products.get(pid)
        return previous is None or not previous.get("description")

    # -------------------------------------------------------------- execução
    def read_one(self, item: dict[str, Any], timeout: float | None) -> tuple[str | None, list[dict[str, Any]]]:
        pid = str(item["id"])
        description = None
        if self.needs_description(pid):
            detail = self.api.fetch_detail(pid, timeout)
            description = str((detail.get("extraInfo") or {}).get("description") or "")
        history = self.api.fetch_stock_history(pid, timeout)
        return description, history

    def fetch_supplier_cnpj(self, changed: list[dict[str, Any]]) -> None:
        """Um detalhe por fornecedor (o CNPJ é do fornecedor, não do produto)."""
        representatives: dict[str, dict[str, Any]] = {}
        for item in changed:
            supplier = str(item.get("suplierCorporateId") or "")
            if supplier and supplier not in representatives:
                representatives[supplier] = item
        with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
            futures = {
                pool.submit(self.api.fetch_detail, str(item["id"])): supplier
                for supplier, item in representatives.items()
            }
            for future in as_completed(futures):
                supplier = futures[future]
                try:
                    detail = future.result()
                    self.supplier_cnpj[supplier] = str((detail.get("suplierCorporate") or {}).get("employerNumber") or "")
                except (ApiError, Exception) as exc:  # noqa: BLE001 - falha aqui só mantém o CNPJ anterior
                    log_progress(f"  CNPJ do fornecedor {supplier} não lido ({exc}); mantido o valor anterior.")

    def apply(self, item: dict[str, Any], description: str | None, history: list[dict[str, Any]]) -> None:
        """Transforma a leitura em registros e acumula o lote (roda na thread principal)."""
        pid = str(item["id"])
        checked_at = _now()
        captured = _iso(checked_at)
        previous = self.prev_products.get(pid, {})
        desc = description if description is not None else str(previous.get("description") or "")
        supplier = str(item.get("suplierCorporateId") or "")
        cnpj = self.supplier_cnpj.get(supplier, str(previous.get("cnpj") or ""))
        record = map_product(item, self.categories, desc, cnpj)

        price_changed = previous.get(PRICE_ALERT_FIELD)
        if previous.get("price") and record["price"] and str(previous["price"]) != record["price"]:
            price_changed = captured
        product_row = {field: record.get(field, "") for field in PRODUCT_WRITE_FIELDS}
        product_row.update(
            {
                PRICE_ALERT_FIELD: price_changed,
                FIRST_SEEN_FIELD: previous.get(FIRST_SEEN_FIELD) or captured,
                "available_quantity": record["available_quantity"],
                "api_updated_at": record["api_updated_at"] or None,
                "updated_at": captured,
            }
        )
        events = api_event_records(pid, history, captured)
        outcome = reconcile(
            pid,
            self.prev_states.get(pid),
            events,
            record["available_quantity"],
            checked_at,
            record["api_updated_at"],
        )
        s = self.summary
        s.reconciled_sales += outcome.recovered_sales
        s.reconciled_restocks += outcome.recovered_restocks
        if outcome.visible_restocks or outcome.recovered_restocks:
            s.restock_products += 1
        for alert in outcome.alerts:
            if alert["error_type"] == OVERFLOW_ERROR:
                s.overflow_alerts += 1
            else:
                s.mismatch_alerts += 1

        self._batch_products.append(product_row)
        self._batch_states.append(outcome.state)
        for event in events + outcome.reconciliation_events:
            self._batch_events[event["event_id"]] = event
        if outcome.stock_changed:
            self._batch_snapshots.append(
                {
                    "observation_id": hashlib.sha256(f"{pid}\x1f{captured}".encode("utf-8")).hexdigest(),
                    "product_id": pid,
                    "availability": record["availability"],
                    "is_active": record["is_active"],
                    "stock": record["stock"],
                    "real_balance": record["real_balance"],
                    "is_listed": True,
                    "observed_at": captured,
                }
            )
        for alert in outcome.alerts:
            self._batch_alerts.append(
                {
                    "run_id": self.run_id,
                    "product_id": pid,
                    "product_name": record["name"],
                    "error_type": alert["error_type"],
                    "error_message": alert["error_message"],
                    "details_json": alert["details_json"],
                    "attempts": 1,
                    "resolved": False,
                }
            )
        self._batch_pids.append(pid)
        self.done.add(pid)
        if pid in self.open_errors:
            self.pending_resolve.add(pid)
        s.processed += 1

    def maybe_flush(self) -> None:
        """Envio em lotes durante a leitura. Fica fora de apply() para que falha de gravação não vire falha de produto."""
        if len(self._batch_pids) >= BATCH_PRODUCTS:
            self.flush()

    def flush(self) -> None:
        """Grava o lote atual (ou só limpa, em simulação). Ordem respeita as chaves estrangeiras."""
        if self._batch_pids and not self.dry_run:
            self.sb.upsert("wedrop_products", self._batch_products, "product_id")
            self.sb.upsert("product_stock_state", self._batch_states, "product_id")
            self.sb.upsert("wedrop_stock_events", list(self._batch_events.values()), "event_id", ignore_duplicates=True)
            if self._batch_snapshots:
                self.sb.upsert("wedrop_stock_snapshots", self._batch_snapshots, "observation_id")
            if self._batch_alerts:
                self.sb.insert_many("scrape_errors", self._batch_alerts)
        self._resolve_pending()
        if self._batch_pids:
            if not self.dry_run and self.run_id is not None:
                _save_checkpoint(self.run_id, self.done)
            acao = "simulado" if self.dry_run else "gravado"
            log_progress(f"  Lote de {len(self._batch_pids)} produto(s) {acao}; total lido: {len(self.done)}.")
        self._batch_products, self._batch_states, self._batch_snapshots = [], [], []
        self._batch_events, self._batch_alerts, self._batch_pids = {}, [], []

    def _resolve_pending(self) -> None:
        """Erros de leitura anteriores são resolvidos quando o produto é lido com sucesso."""
        if not self.pending_resolve:
            return
        ids = sorted(self.pending_resolve)
        self.pending_resolve.clear()
        for pid in ids:
            self.open_errors.pop(pid, None)
        self.summary.resolved_errors += len(ids)
        if self.dry_run:
            return
        for start in range(0, len(ids), 100):
            chunk = ids[start : start + 100]
            self.sb.patch(
                "scrape_errors",
                {
                    "product_id": f"in.({','.join(chunk)})",
                    "resolved": "eq.false",
                    "error_type": "neq.window_overflow_reconciled",
                },
                {"resolved": True, "resolved_at": _iso(_now())},
            )

    def write_final_errors(self, failing: list[dict[str, Any]]) -> None:
        """Falhas persistentes: gravadas só depois da leitura completa e das novas tentativas."""
        self.summary.still_failing = failing
        if self.dry_run or not failing:
            return
        new_rows = []
        for entry in failing:
            pid = entry["item"]["id"]
            pid = str(pid)
            existing = [row for row in self.open_errors.get(pid, []) if row.get("error_type") != OVERFLOW_ERROR]
            body = {
                "run_id": self.run_id,
                "error_type": entry["kind"],
                "error_message": entry["message"][:500],
                "attempts": entry["attempts"],
            }
            if existing:
                for row in existing:
                    self.sb.patch("scrape_errors", {"id": f"eq.{row['id']}"}, {**body, "attempts": int(row.get("attempts") or 1) + entry["attempts"]})
            else:
                new_rows.append(
                    {
                        **body,
                        "product_id": pid,
                        "product_name": str(entry["item"].get("name") or ""),
                        "details_json": {"categoria": str(entry["item"].get("category") or "")},
                        "resolved": False,
                    }
                )
        if new_rows:
            self.sb.insert_many("scrape_errors", new_rows)


def _begin_run(sb: SupabaseApi, started: datetime) -> tuple[int, set[str]]:
    """Cria o registro da coleta ou retoma a interrompida deste mesmo computador."""
    running = sb.fetch_filtered(
        "scrape_runs", "id,started_at,status", {"status": "eq.running", "order": "started_at.desc"}
    )
    for row in running:
        run_id = int(row["id"])
        if _checkpoint_path(run_id).is_file():
            log_progress(f"Retomando a coleta interrompida {run_id} deste computador (checkpoint da própria rodada).")
            return run_id, _load_checkpoint(run_id)
        run_started = _parse_stored(row.get("started_at"))
        if run_started and started - run_started < timedelta(minutes=STALE_RUN_MINUTES):
            raise RunBlockedError(f"coleta {run_id} em andamento desde {row.get('started_at')}")
        sb.patch(
            "scrape_runs",
            {"id": f"eq.{run_id}"},
            {"status": "failed", "finished_at": _iso(started), "details_json": {"motivo": "interrompida; sem processo ativo"}},
        )
        log_progress(f"Coleta {run_id} marcada como interrompida (sem processo ativo há mais de {STALE_RUN_MINUTES} min).")
    created = sb.insert("scrape_runs", {"status": "running", "started_at": _iso(started)})
    return int(created["id"]), set()


def _read_pool(
    collection: _Collection,
    items: list[dict[str, Any]],
    workers: int,
    timeout: float | None,
) -> tuple[list[tuple[dict[str, Any], str | None, list[dict[str, Any]]]], list[tuple[dict[str, Any], Exception]]]:
    """Lê os itens em paralelo. Devolve (sucessos, falhas) sem tocar no lote (thread principal aplica)."""
    ok: list[tuple[dict[str, Any], str | None, list[dict[str, Any]]]] = []
    failed: list[tuple[dict[str, Any], Exception]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(collection.read_one, item, timeout): item for item in items}
        for future in as_completed(futures):
            item = futures[future]
            try:
                description, history = future.result()
            except Exception as exc:  # noqa: BLE001 - qualquer falha de leitura entra na fila de reprocesso
                failed.append((item, exc))
            else:
                ok.append((item, description, history))
    return ok, failed


def _kind_of(exc: Exception) -> str:
    return exc.kind if isinstance(exc, ApiError) else "parse_error"


def _collect(
    sb: SupabaseApi,
    api: WeDropApi,
    *,
    dry_run: bool,
    limit: int | None,
) -> int:
    started = _now()
    t0 = time.monotonic()
    missing = sb.missing_schema()
    if missing:
        log_progress(f"migração pendente: rode {MIGRATION_FILE} no SQL Editor do Supabase. Faltando: {'; '.join(missing)}")
        return EXIT_FAILED

    run_id: int | None = None
    done: set[str] = set()
    if not dry_run:
        run_id, done = _begin_run(sb, started)
    collection = _Collection(sb, api, run_id, dry_run, done)
    summary = collection.summary
    try:
        t = time.monotonic()
        catalog = api.fetch_catalog()
        declared = getattr(api, "catalog_declared_total", None)
        if declared and declared != len(catalog):
            log_progress(f"Aviso: o site declara {declared} produto(s) e a listagem trouxe {len(catalog)}; seguindo com a listagem.")
        categories = api.fetch_categories()
        collection.categories = {str(c["id"]): c for c in categories}
        summary.catalog_total = len(catalog)
        collection.load_remote_state()
        summary.timings["catálogo_s"] = round(time.monotonic() - t, 1)
        log_progress(f"Catálogo: {len(catalog)} produto(s) no site; {len(collection.prev_states)} com estado salvo.")

        changed, unchanged = collection.classify(catalog, limit)
        summary.changed, summary.unchanged = len(changed), len(unchanged)
        log_progress(f"Alterados desde a última leitura: {len(changed)}; sem alteração: {len(unchanged)}.")
        for item in unchanged:
            pid = str(item["id"])
            collection.done.add(pid)
            if pid in collection.open_errors:
                collection.pending_resolve.add(pid)
        summary.processed += len(unchanged)
        collection._resolve_pending()

        t = time.monotonic()
        collection.fetch_supplier_cnpj(changed)
        summary.timings["fornecedores_s"] = round(time.monotonic() - t, 1)

        # Leitura principal: alterados em paralelo; falhas só entram na fila (não param a leitura)
        t = time.monotonic()
        ok, failed = _read_pool(collection, changed, READ_WORKERS, None)
        for item, description, history in ok:
            _apply_safely(collection, item, description, history, failed)
            collection.maybe_flush()
        collection.flush()
        summary.failed_first_pass = len(failed)
        summary.timings["leitura_s"] = round(time.monotonic() - t, 1)
        log_progress(f"Leitura concluída: {len(ok)} lido(s), {len(failed)} com falha (serão reprocessados).")

        # Reprocessamento: só depois da leitura completa, só as falhas, com mais tempo e menos paralelismo
        t = time.monotonic()
        pending = failed
        attempts: dict[str, int] = {}
        for pid_item, _exc in failed:
            attempts[str(pid_item["id"])] = 1
        for index in range(RETRY_PASSES):
            if not pending:
                break
            time.sleep(0 if dry_run else RETRY_PAUSE_SECONDS)
            log_progress(f"Reprocessamento {index + 1}/{RETRY_PASSES}: {len(pending)} produto(s).")
            ok, pending_next = _read_pool(
                collection, [item for item, _ in pending], RETRY_WORKERS[index], RETRY_TIMEOUTS[index]
            )
            for item, description, history in ok:
                before = len(pending_next)
                _apply_safely(collection, item, description, history, pending_next)
                if len(pending_next) == before:
                    summary.recovered_on_retry += 1
                collection.maybe_flush()
            collection.flush()
            for item, _exc in pending_next:
                attempts[str(item["id"])] = attempts.get(str(item["id"]), 1) + 1
            pending = pending_next
        summary.timings["reprocessamento_s"] = round(time.monotonic() - t, 1)

        final_failing = [
            {
                "item": item,
                "kind": _kind_of(exc),
                "message": str(exc),
                "attempts": attempts.get(str(item["id"]), 1),
            }
            for item, exc in pending
        ]
        collection.write_final_errors(final_failing)
        if not dry_run:
            sb.delete("wedrop_stock_snapshots", {"observed_at": f"lt.{_iso(started - timedelta(days=SNAPSHOT_RETENTION_DAYS))}"})

        status = "success" if not final_failing else ("partial_error" if summary.processed else "failed")
        _report(collection, status, time.monotonic() - t0)
        if not dry_run and run_id is not None:
            sb.patch(
                "scrape_runs",
                {"id": f"eq.{run_id}"},
                {
                    "status": status,
                    "finished_at": _iso(_now()),
                    "duration_seconds": int(time.monotonic() - t0),
                    "total_expected": summary.catalog_total,
                    "total_processed": len(collection.done),
                    "total_failed": len(final_failing),
                    "total_recovered_on_retry": summary.recovered_on_retry,
                    "total_reconciled_sales_units": summary.reconciled_sales,
                    "total_restocks_detected": summary.restock_products,
                    "details_json": {"tempos": summary.timings, "alertas_estouro": summary.overflow_alerts,
                                     "alertas_divergencia": summary.mismatch_alerts},
                },
            )
            if status == "success" and _checkpoint_path(run_id).is_file():
                _checkpoint_path(run_id).unlink()
        return EXIT_OK if status == "success" else EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - registra a coleta como falha e preserva o checkpoint
        log_progress(f"Coleta encerrada com erro: {type(exc).__name__}: {exc}")
        if not dry_run and run_id is not None:
            try:
                sb.patch(
                    "scrape_runs",
                    {"id": f"eq.{run_id}"},
                    {"status": "failed", "finished_at": _iso(_now()), "details_json": {"erro": str(exc)[:500]}},
                )
            except Exception:  # noqa: BLE001
                log_progress("Não foi possível registrar a falha da coleta no Supabase; o checkpoint foi preservado.")
        return EXIT_FAILED


def _apply_safely(
    collection: _Collection,
    item: dict[str, Any],
    description: str | None,
    history: list[dict[str, Any]],
    failed: list[tuple[dict[str, Any], Exception]],
) -> None:
    try:
        collection.apply(item, description, history)
    except Exception as exc:  # noqa: BLE001 - dado que não casa com o formato vai para a fila
        failed.append((item, ApiError(f"dado inesperado: {exc}", kind="parse_error")))


def _report(collection: _Collection, status: str, seconds: float) -> None:
    s = collection.summary
    log_progress(
        f"Resumo ({status}): {s.processed} processado(s); "
        f"{len(s.still_failing)} com erro final; {s.recovered_on_retry} recuperado(s) no reprocessamento."
    )
    log_progress(
        f"Reconciliação: {s.reconciled_sales} unidade(s) de venda recuperadas pelo saldo; "
        f"{s.reconciled_restocks} de reposição; alertas de estouro: {s.overflow_alerts}."
    )
    log_progress(f"Tempos: {s.timings}; total {round(seconds, 1)} s.")
    if collection.dry_run:
        log_progress("SIMULAÇÃO: nada foi gravado no Supabase nem em arquivos locais.")


def run_collection(
    mode: str,
    *,
    supabase: SupabaseApi | None = None,
    api: WeDropApi | None = None,
    lock_path: Path | None = None,
    limit: int | None = None,
) -> int:
    """Ponto de entrada: mode 'diaria' (grava) ou 'simular' (somente leitura)."""
    sb = supabase or SupabaseApi.from_environment()
    client = api or WeDropApi.from_environment()
    if mode == "simular":
        return _collect(sb, client, dry_run=True, limit=limit)
    try:
        with ExitStack() as stack:
            stack.enter_context(collection_lock(lock_path or LOCK_FILE))
            try:
                return _collect(sb, client, dry_run=False, limit=None)
            except RunBlockedError as exc:
                log_progress(f"Outra coleta do WeDrop está em andamento ({exc}). Esta execução não começou.")
                _record_skipped(sb)
                return EXIT_LOCKED
    except CollectionLockedError:
        log_progress("Outra coleta do WeDrop já está em execução neste computador. Esta execução não começou.")
        _record_skipped(sb)
        return EXIT_LOCKED
    except SupabaseError as exc:
        log_progress(f"Supabase indisponível: {exc}")
        return EXIT_FAILED


def _record_skipped(sb: Any) -> None:
    """Registra a tentativa bloqueada (status skipped_locked), se o Supabase responder."""
    now = _iso(_now())
    try:
        sb.insert("scrape_runs", {"status": "skipped_locked", "started_at": now, "finished_at": now, "duration_seconds": 0})
    except Exception:  # noqa: BLE001 - sem Supabase, o bloqueio ainda é registrado no log
        log_progress("(não foi possível registrar skipped_locked no Supabase)")
