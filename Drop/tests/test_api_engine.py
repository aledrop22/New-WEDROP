"""Motor da coleta pela API com Supabase e API simulados em memória.

Cobre: trava e coleta já em andamento, falha com recuperação no reprocessamento, falha persistente
(gravada uma vez, sem duplicar), resolução quando o produto volta a ser lido e modo simulação.
"""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from wedrop.api import engine
from wedrop.api.client import ApiError
from wedrop.api.history import BRT
from wedrop.api.supabase_io import SupabaseError
from wedrop.lock import collection_lock

TABLES = (
    "wedrop_products", "product_stock_state", "wedrop_stock_events", "wedrop_stock_snapshots",
    "scrape_runs", "scrape_errors",
)


def _match(row: dict, filters: dict | None) -> bool:
    for key, condition in (filters or {}).items():
        if key in ("order", "select", "limit", "offset"):
            continue
        op, _, value = condition.partition(".")
        current = row.get(key)
        current_text = "" if current is None else str(current).lower()
        if op == "eq":
            if current_text != value.lower():
                return False
        elif op == "neq":
            if current_text == value.lower():
                return False
        elif op == "lt":
            if not current_text < value.lower():
                return False
        elif op == "in":
            options = {v.strip() for v in value.strip("()").split(",")}
            if str(current) not in options:
                return False
        else:
            raise AssertionError(f"filtro não suportado no fake: {condition}")
    return True


class FakeSupabase:
    def __init__(self, missing: list[str] | None = None):
        self.tables: dict[str, list[dict]] = {name: [] for name in TABLES}
        self.missing = missing or []
        self._next_id = 1

    def missing_schema(self):
        return list(self.missing)

    def fetch_all(self, table, select, order, filters=None):
        return [dict(r) for r in self.tables[table] if _match(r, filters)]

    def fetch_filtered(self, table, select, filters):
        return [dict(r) for r in self.tables[table] if _match(r, filters)]

    def upsert(self, table, rows, on_conflict, ignore_duplicates=False):
        index = {str(r[on_conflict]): r for r in self.tables[table]}
        for row in rows:
            key = str(row[on_conflict])
            if key in index:
                if not ignore_duplicates:
                    index[key].update(row)
                continue
            stored = dict(row)
            self.tables[table].append(stored)
            index[key] = stored

    def insert_many(self, table, rows):
        for row in rows:
            self.insert(table, row)

    def insert(self, table, row):
        stored = {"id": self._next_id, **row}
        self._next_id += 1
        self.tables[table].append(stored)
        return dict(stored)

    def patch(self, table, filters, body):
        for row in self.tables[table]:
            if _match(row, filters):
                row.update(body)

    def delete(self, table, filters):
        self.tables[table] = [r for r in self.tables[table] if not _match(r, filters)]

    def close(self):
        pass


class FakeApi:
    def __init__(self, catalog, categories, details, histories, failures=None):
        self.catalog = catalog
        self.categories = categories
        self.details = details
        self.histories = histories
        self.failures = {k: list(v) for k, v in (failures or {}).items()}
        self.history_calls: list[str] = []

    def fetch_catalog(self):
        return [dict(i) for i in self.catalog]

    def fetch_categories(self):
        return [dict(c) for c in self.categories]

    def fetch_detail(self, product_id, timeout=None):
        return self.details[str(product_id)]

    def fetch_stock_history(self, product_id, timeout=None):
        self.history_calls.append(str(product_id))
        queue = self.failures.get(str(product_id))
        if queue:
            raise queue.pop(0)
        return [dict(r) for r in self.histories.get(str(product_id), [])]


def _item(pid, qty, updated="2026-12-05T10:00:00.000Z"):
    return {
        "id": pid, "sku": f"SKU{pid}", "name": f"Produto {pid} de teste", "ean": "", "ncm": "1",
        "price": 10, "availableQuantity": qty, "updatedAt": updated, "categoryId": 2,
        "category": {"name": "Carrinhos"}, "suplierCorporateId": 7,
        "suplierCorporate": {"corporateName": "FORNECEDOR", "state": "SP"},
    }


CATEGORIES = [{"id": 1, "name": "Brinquedos", "parentId": None}, {"id": 2, "name": "Carrinhos", "parentId": 1}]
DETAILS = {
    pid: {"extraInfo": {"description": f"Descrição {pid}"}, "suplierCorporate": {"employerNumber": "12.345.678/0001-90"}}
    for pid in ("1", "2", "3")
}
HISTORIES = {
    "1": [{"type": "S", "totalQuantity": 1, "createdAt": "2026-12-05T12:00:00.000Z", "invoiceKey": None}],
    "2": [{"type": "E", "totalQuantity": 4, "createdAt": "2026-12-05T11:00:00.000Z", "invoiceKey": None}],
    "3": [],
}


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.folder = Path(self._folder.name)
        self._patches = [
            mock.patch.object(engine, "DATA_DIR", self.folder),
            mock.patch.object(engine, "RETRY_PAUSE_SECONDS", 0),
        ]
        for patch in self._patches:
            patch.start()
        self.lock_path = self.folder / "coleta.lock"

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        self._folder.cleanup()


class EngineFlowTest(EngineTestBase):
    def _api(self, failures=None):
        catalog = [_item("1", 10), _item("2", 4), _item("3", 8)]
        return FakeApi(catalog, CATEGORIES, DETAILS, HISTORIES, failures)

    def test_failed_product_is_retried_after_read_and_error_is_recorded_once(self):
        sb = FakeSupabase()
        api = self._api(failures={
            "2": [ApiError("tempo esgotado", kind="timeout")],          # falha 1x, passa no reprocessamento
            "3": [ApiError("HTTP 500", kind="scrape_error") for _ in range(20)],  # falha sempre
        })

        rc = engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)

        self.assertEqual(rc, engine.EXIT_FAILED)  # coleta parcial
        self.assertEqual({r["product_id"] for r in sb.tables["wedrop_products"]}, {"1", "2"})
        self.assertNotIn("3", {r["product_id"] for r in sb.tables["wedrop_products"]})
        self.assertEqual(api.history_calls.count("3"), 4)  # 1 leitura + 3 passadas de reprocesso
        open_rows = [r for r in sb.tables["scrape_errors"] if r["resolved"] is False]
        self.assertEqual(len(open_rows), 1)
        self.assertEqual(open_rows[0]["product_id"], "3")
        self.assertEqual(open_rows[0]["attempts"], 4)
        run = sb.tables["scrape_runs"][-1]
        self.assertEqual(run["status"], "partial_error")
        self.assertEqual(run["total_recovered_on_retry"], 1)
        self.assertEqual(run["total_failed"], 1)

    def test_second_run_does_not_duplicate_open_error_or_reread_unchanged(self):
        sb = FakeSupabase()
        api = self._api(failures={"3": [ApiError("HTTP 500") for _ in range(40)]})
        engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)
        calls_after_first = list(api.history_calls)

        engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)

        new_calls = api.history_calls[len(calls_after_first):]
        self.assertEqual(sorted(set(new_calls)), ["3"])  # só o produto que nunca teve estado salvo
        open_rows = [r for r in sb.tables["scrape_errors"] if r["resolved"] is False and r["product_id"] == "3"]
        self.assertEqual(len(open_rows), 1)

    def test_error_is_resolved_when_product_reads_successfully_again(self):
        sb = FakeSupabase()
        api = self._api(failures={"3": [ApiError("HTTP 500") for _ in range(40)]})
        engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)
        api.failures = {}  # o site voltou

        rc = engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)

        self.assertEqual(rc, engine.EXIT_OK)
        self.assertEqual(sb.tables["scrape_errors"][0]["resolved"], True)
        self.assertIn("3", {r["product_id"] for r in sb.tables["wedrop_products"]})
        self.assertEqual(sb.tables["scrape_runs"][-1]["status"], "success")

    def test_stock_change_creates_reconciliation_only_after_baseline(self):
        sb = FakeSupabase()
        engine.run_collection("diaria", supabase=sb, api=self._api(), lock_path=self.lock_path)
        # Produto 1: saldo anterior 10; agora 6, e o histórico visível não tem nada novo (janela pequena)
        catalog = [_item("1", 6, "2026-12-05T13:00:00.000Z"), _item("2", 4), _item("3", 8)]
        api = FakeApi(catalog, CATEGORIES, DETAILS, HISTORIES)

        engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)

        rec = [r for r in sb.tables["wedrop_stock_events"] if r["source"] == "reconciliacao_saldo"]
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["quantity"], 4)  # 10 esperadas - 6 atuais = 4 sem explicação no histórico
        errors = [r for r in sb.tables["scrape_errors"] if r["product_id"] == "1"]
        self.assertEqual(errors[0]["error_type"], "stock_mismatch")

    def test_simulation_writes_nothing(self):
        sb = FakeSupabase()
        api = self._api(failures={"3": [ApiError("HTTP 500") for _ in range(40)]})

        rc = engine.run_collection("simular", supabase=sb, api=api)

        # Produto 3 falha de propósito: a simulação informa coleta parcial (código diferente de zero)
        self.assertEqual(rc, engine.EXIT_FAILED)
        for name in TABLES:
            self.assertEqual(sb.tables[name], [], name)
        self.assertFalse(any(self.folder.glob("checkpoint_*.json")))

    def test_supabase_write_failure_aborts_run_instead_of_retrying_products(self):
        class BrokenProducts(FakeSupabase):
            def upsert(self, table, rows, on_conflict, ignore_duplicates=False):
                if table == "wedrop_products":
                    raise SupabaseError("Supabase indisponível (teste)")
                return super().upsert(table, rows, on_conflict, ignore_duplicates)

        sb = BrokenProducts()
        api = self._api()
        rc = engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)
        self.assertEqual(rc, engine.EXIT_FAILED)
        self.assertEqual(sb.tables["scrape_runs"][-1]["status"], "failed")
        self.assertEqual(api.history_calls.count("1"), 1)  # não foi tratado como falha de produto

    def test_pending_migration_stops_cleanly(self):
        sb = FakeSupabase(missing=["product_stock_state (tabela não existe)"])
        rc = engine.run_collection("diaria", supabase=sb, api=self._api(), lock_path=self.lock_path)
        self.assertEqual(rc, engine.EXIT_FAILED)
        self.assertEqual(sb.tables["scrape_runs"], [])


class RunLockTest(EngineTestBase):
    def test_local_lock_held_returns_locked_and_records_skipped(self):
        sb = FakeSupabase()
        api = FakeApi([], CATEGORIES, DETAILS, HISTORIES)
        with collection_lock(self.lock_path):
            rc = engine.run_collection("diaria", supabase=sb, api=api, lock_path=self.lock_path)
        self.assertEqual(rc, engine.EXIT_LOCKED)
        self.assertEqual(sb.tables["scrape_runs"][0]["status"], "skipped_locked")

    def test_fresh_running_run_without_checkpoint_blocks(self):
        sb = FakeSupabase()
        started = datetime.now(BRT) - timedelta(minutes=5)
        sb.tables["scrape_runs"].append({"id": 41, "status": "running", "started_at": started.isoformat(timespec="seconds")})
        rc = engine.run_collection("diaria", supabase=sb, api=FakeApi([], CATEGORIES, DETAILS, HISTORIES), lock_path=self.lock_path)
        self.assertEqual(rc, engine.EXIT_LOCKED)
        self.assertEqual(sb.tables["scrape_runs"][0]["status"], "running")
        self.assertEqual(sb.tables["scrape_runs"][-1]["status"], "skipped_locked")

    def test_stale_running_run_is_closed_and_collection_proceeds(self):
        sb = FakeSupabase()
        started = datetime.now(BRT) - timedelta(hours=2)
        sb.tables["scrape_runs"].append({"id": 42, "status": "running", "started_at": started.isoformat(timespec="seconds")})
        rc = engine.run_collection("diaria", supabase=sb, api=FakeApi([], CATEGORIES, DETAILS, HISTORIES), lock_path=self.lock_path)
        self.assertEqual(rc, engine.EXIT_OK)
        self.assertEqual(sb.tables["scrape_runs"][0]["status"], "failed")
        self.assertEqual(sb.tables["scrape_runs"][-1]["status"], "success")


if __name__ == "__main__":
    unittest.main()
