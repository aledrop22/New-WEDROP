"""Movimentações da API: tipos, fuso BRT e IDs iguais aos já gravados pelo scraper."""

import unittest

from wedrop.api.history import api_event_records, brt_date_text, parse_api_datetime
from wedrop.storage.stock_events import event_fingerprint


class HistoryTest(unittest.TestCase):
    def test_sale_and_restock_types_and_signs(self):
        rows = [
            {"type": "S", "totalQuantity": 1, "createdAt": "2026-12-05T11:35:35.623Z", "invoiceKey": None},
            {"type": "E", "totalQuantity": 60, "createdAt": "2026-11-30T21:10:52.499Z", "invoiceKey": None},
        ]
        sale, restock = api_event_records("33140", rows, "2026-12-05T12:00:00-03:00")
        self.assertEqual(sale["movement_type"], "SAÍDA")
        self.assertEqual(sale["event_kind"], "sale")
        self.assertEqual(sale["quantity"], 1)
        self.assertEqual(restock["movement_type"], "ENTRADA")
        self.assertEqual(restock["event_kind"], "stock_in")
        self.assertEqual(restock["quantity"], 60)

    def test_utc_is_converted_to_sao_paulo_time(self):
        rows = [{"type": "S", "totalQuantity": 1, "createdAt": "2026-12-05T11:35:35.623Z"}]
        record = api_event_records("33140", rows, "x")[0]
        self.assertEqual(record["event_at"], "2026-12-05T08:35:35-03:00")
        self.assertEqual(record["event_at_raw"], "05/12/2026, 08:35:35")

    def test_evening_sale_stays_on_same_brt_day(self):
        # 04/12 22:30 em São Paulo é 05/12 01:30 em UTC: não pode cair no dia 05
        rows = [{"type": "S", "totalQuantity": 2, "createdAt": "2026-12-05T01:30:00.000Z"}]
        record = api_event_records("1", rows, "x")[0]
        self.assertEqual(record["event_at_raw"], "04/12/2026, 22:30:00")
        self.assertEqual(record["event_at"], "2026-12-04T22:30:00-03:00")

    def test_event_id_equals_id_of_dom_scraped_event(self):
        # Mesmo texto que o scraper pelo DOM gravava: tipo, quantidade com sinal, data BRT e NF vazia
        dom_id = event_fingerprint(
            "33140",
            {"type": "SAÍDA", "quantity": "-1 unidades", "date": "05/12/2026, 08:35:35", "nf_key": ""},
        )
        rows = [{"type": "S", "totalQuantity": 1, "createdAt": "2026-12-05T11:35:35.623Z", "invoiceKey": None}]
        self.assertEqual(api_event_records("33140", rows, "x")[0]["event_id"], dom_id)

    def test_ids_are_stable_across_reads(self):
        rows = [{"type": "E", "totalQuantity": 10, "createdAt": "2026-12-01T10:00:00.000Z", "invoiceKey": "CHAVE"}]
        first = api_event_records("9", rows, "a")[0]["event_id"]
        second = api_event_records("9", rows, "b")[0]["event_id"]
        self.assertEqual(first, second)

    def test_metadata_fields(self):
        rows = [{"type": "S", "totalQuantity": 1, "createdAt": "2026-12-05T11:35:35.623Z"}]
        record = api_event_records("1", rows, "2026-12-05T12:00:00-03:00")[0]
        self.assertEqual(record["source"], "historico")
        self.assertEqual(record["scraped_at"], "2026-12-05T12:00:00-03:00")
        self.assertEqual(record["recorded_at"], "2026-12-05T12:00:00-03:00")

    def test_parse_and_format_helpers(self):
        self.assertEqual(brt_date_text(parse_api_datetime("2026-12-05T01:30:00Z")), "04/12/2026, 22:30:00")


if __name__ == "__main__":
    unittest.main()
