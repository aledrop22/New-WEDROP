"""Reconciliação de saldo: critérios de aceite e idempotência."""

import unittest
from datetime import datetime, timedelta, timezone

from wedrop.api.history import BRT
from wedrop.api.reconciliation import OVERFLOW_ERROR, RECONCILED_SOURCE, reconcile

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=BRT)


def sale(minutes_after_base: int, quantity: int, base: str = "2026-12-05T09:00:00-03:00") -> dict:
    start = datetime.fromisoformat(base)
    return {
        "event_id": f"s{minutes_after_base}-{quantity}",
        "event_kind": "sale",
        "quantity": quantity,
        "event_at": (start + timedelta(minutes=minutes_after_base)).isoformat(timespec="seconds"),
    }


def restock(minutes_after_base: int, quantity: int, base: str = "2026-12-05T09:00:00-03:00") -> dict:
    event = sale(minutes_after_base, quantity, base)
    return {**event, "event_id": f"r{minutes_after_base}-{quantity}", "event_kind": "stock_in"}


PREVIOUS = {
    "product_id": "1",
    "last_stock": 90,
    "last_event_at": "2026-12-05T08:00:00-03:00",
    "last_checked_at": "2026-12-05T08:30:00-03:00",
    "sold_since_restock": 0,
    "last_restock_at": None,
    "last_restock_qty": None,
    "is_high_velocity": False,
}


class ReconciliationAcceptanceTest(unittest.TestCase):
    def test_window_overflow_recovers_missing_sales(self):
        # Saldo anterior 90, atual 60, só 12 unidades visíveis (10 movimentações: janela cheia)
        events = [sale(i + 1, 2 if i < 2 else 1) for i in range(10)]
        self.assertEqual(sum(e["quantity"] for e in events), 12)

        outcome = reconcile("1", PREVIOUS, events, 60, NOW)

        self.assertEqual(outcome.visible_sales, 12)
        self.assertEqual(outcome.recovered_sales, 18)
        self.assertEqual(len(outcome.reconciliation_events), 1)
        rec = outcome.reconciliation_events[0]
        self.assertEqual(rec["event_kind"], "sale")
        self.assertEqual(rec["quantity"], 18)
        self.assertEqual(rec["source"], RECONCILED_SOURCE)
        self.assertEqual(rec["event_at"], NOW.isoformat(timespec="seconds"))
        # Total real do dia: 12 do histórico + 18 recuperadas = 30
        self.assertEqual(outcome.visible_sales + outcome.recovered_sales, 30)
        self.assertTrue(outcome.saturated)
        self.assertTrue(outcome.state["is_high_velocity"])
        self.assertEqual(outcome.state["last_stock"], 60)
        alert = outcome.alerts[0]
        self.assertEqual(alert["error_type"], OVERFLOW_ERROR)
        self.assertEqual(alert["details_json"]["vendas_recuperadas"], 18)
        self.assertEqual(alert["details_json"]["saldo_anterior"], 90)
        self.assertEqual(alert["details_json"]["saldo_atual"], 60)
        self.assertEqual(alert["details_json"]["vendas_visiveis"], 12)

    def test_restock_then_sales_tracks_batch_burn(self):
        # +100 unidades e 10 vendidas depois: lote de 100, 10 vendidas, 10%
        previous = {**PREVIOUS, "last_stock": 0, "last_event_at": "2026-12-05T08:00:00-03:00"}
        events = [restock(30, 100), sale(90, 10)]

        outcome = reconcile("1", previous, events, 90, NOW)

        self.assertEqual(outcome.recovered_sales, 0)
        self.assertEqual(outcome.state["last_restock_qty"], 100)
        self.assertEqual(outcome.state["sold_since_restock"], 10)
        self.assertEqual(outcome.state["sold_since_restock"] / outcome.state["last_restock_qty"] * 100, 10.0)
        self.assertEqual(outcome.alerts, [])
        self.assertFalse(outcome.saturated)

    def test_restock_missing_from_window_is_recorded_as_entry(self):
        outcome = reconcile("1", {**PREVIOUS, "last_stock": 10}, [], 50, NOW)
        self.assertEqual(outcome.recovered_restocks, 40)
        self.assertEqual(outcome.reconciliation_events[0]["event_kind"], "stock_in")
        self.assertEqual(outcome.state["last_restock_qty"], 40)
        self.assertEqual(outcome.state["sold_since_restock"], 0)


class ReconciliationBehaviourTest(unittest.TestCase):
    def test_first_read_only_sets_baseline(self):
        events = [sale(10, 3), restock(5, 20)]
        outcome = reconcile("1", None, events, 17, NOW)
        self.assertEqual(outcome.reconciliation_events, [])
        self.assertEqual(outcome.alerts, [])
        self.assertEqual(outcome.state["last_stock"], 17)
        self.assertEqual(outcome.state["last_restock_qty"], 20)
        self.assertEqual(outcome.state["sold_since_restock"], 3)

    def test_already_seen_events_are_not_counted_again(self):
        events = [sale(10, 3)]
        previous = {**PREVIOUS, "last_stock": 97, "last_event_at": "2026-12-05T09:10:00-03:00"}
        outcome = reconcile("1", previous, events, 97, NOW)
        self.assertEqual(outcome.visible_sales, 0)
        self.assertEqual(outcome.reconciliation_events, [])

    def test_unexplained_difference_without_full_window_is_mismatch(self):
        events = [sale(10, 3)]
        outcome = reconcile("1", {**PREVIOUS, "last_stock": 10}, events, 0, NOW)
        self.assertFalse(outcome.saturated)
        self.assertEqual(outcome.alerts[0]["error_type"], "stock_mismatch")
        self.assertEqual(outcome.recovered_sales, 7)

    def test_idempotent_same_inputs_same_reconciliation_ids(self):
        events = [sale(i + 1, 1) for i in range(10)]
        first = reconcile("1", PREVIOUS, events, 60, NOW)
        second = reconcile("1", PREVIOUS, events, 60, NOW)
        self.assertEqual(
            [e["event_id"] for e in first.reconciliation_events],
            [e["event_id"] for e in second.reconciliation_events],
        )

    def test_next_transition_gets_a_new_id(self):
        events = [sale(i + 1, 1) for i in range(10)]
        first = reconcile("1", PREVIOUS, events, 60, NOW)
        later = {**PREVIOUS, "last_stock": 60, "last_checked_at": NOW.isoformat(timespec="seconds"),
                 "last_event_at": events[-1]["event_at"]}
        second = reconcile("1", later, [], 40, NOW + timedelta(hours=2))
        self.assertNotEqual(first.reconciliation_events[0]["event_id"], second.reconciliation_events[0]["event_id"])


if __name__ == "__main__":
    unittest.main()
