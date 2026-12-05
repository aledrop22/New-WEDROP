"""Mapeamento do catálogo da API para o formato já gravado no banco."""

import unittest

from wedrop.api.mapping import (
    availability_from_stock,
    format_measure,
    format_price,
    map_product,
    stock_value,
    top_level_category,
)

CATEGORIES = {
    "146": {"id": 146, "name": "Potes, Marmitas e Mantimentos", "parentId": 10},
    "10": {"id": 10, "name": "Cozinha", "parentId": None},
    "110": {"id": 110, "name": "Brinquedos", "parentId": None},
}

ITEM = {
    "id": 33140,
    "sku": "PTE-006",
    "name": "WE DROP - Pote Hermético Retangular de Vidro 640ml",
    "ean": "0631911390524",
    "ncm": "70134290",
    "price": 9.99,
    "weight": 600,
    "height": 8.5,
    "width": 19.5,
    "length": 15,
    "availableQuantity": 1429,
    "soldQuantity": None,
    "updatedAt": "2026-12-05T11:35:35.827Z",
    "categoryId": 146,
    "category": {"name": "Potes, Marmitas e Mantimentos"},
    "suplier": {"name": "OLINDA IMPORTACAO"},
    "suplierCorporate": {"corporateName": "OLINDA IMPORTACAO E COMERCIO LTDA", "state": "MG"},
    "suplierCorporateId": 73,
}


class MappingTest(unittest.TestCase):
    def test_price_uses_site_format_with_nbsp_and_comma(self):
        self.assertEqual(format_price(9.99), "R$ 9,99")
        self.assertEqual(format_price(1299), "R$ 1.299,00")
        self.assertEqual(format_price(None), "")

    def test_measures_keep_site_units(self):
        self.assertEqual(format_measure(600, "g"), "600g")
        self.assertEqual(format_measure(8.5, "cm"), "8.5cm")
        self.assertEqual(format_measure(0, "cm"), "")
        self.assertEqual(format_measure(None, "g"), "")

    def test_stock_is_available_quantity_only(self):
        # publishBand/sellerStock não definem o selo (verificado no site: 11 un. com publishBand 5 = DISPONÍVEL)
        self.assertEqual(stock_value({"sellerStock": 7, "publishBand": 3, "availableQuantity": 11}), 11)
        self.assertEqual(stock_value({"publishBand": 5, "availableQuantity": 11}), 11)
        self.assertEqual(stock_value({"availableQuantity": 1429}), 1429)
        self.assertEqual(stock_value({"availableQuantity": None}), 0)

    def test_eleven_units_with_publish_band_five_is_available_on_site(self):
        self.assertEqual(availability_from_stock(stock_value({"availableQuantity": 11, "publishBand": 5})), "DISPONÍVEL")

    def test_selo_threshold_matches_site_rule(self):
        # 0 ou menos: indisponível; até 5: reservado (mostrado como INDISPONÍVEL); acima de 5: DISPONÍVEL
        self.assertEqual(availability_from_stock(0), "INDISPONÍVEL")
        self.assertEqual(availability_from_stock(5), "INDISPONÍVEL")
        self.assertEqual(availability_from_stock(6), "DISPONÍVEL")

    def test_category_is_top_level(self):
        self.assertEqual(top_level_category(146, CATEGORIES), "Cozinha")
        self.assertEqual(top_level_category(110, CATEGORIES), "Brinquedos")
        self.assertEqual(top_level_category(999, CATEGORIES), "")

    def test_full_record_matches_stored_format(self):
        record = map_product(ITEM, CATEGORIES, description="Descrição", cnpj="45.871.536/0001-10")
        self.assertEqual(record["product_id"], "33140")
        self.assertEqual(record["name"], "Pote Hermético Retangular de Vidro 640ml")
        self.assertEqual(record["category"], "Cozinha")
        self.assertEqual(record["url"], "https://dash.wedrop.com.br/catalog/33140")
        self.assertEqual(record["sku"], "PTE-006")
        self.assertEqual(record["ean"], "0631911390524")
        self.assertEqual(record["price"], "R$ 9,99")
        self.assertEqual(record["availability"], "DISPONÍVEL")
        self.assertEqual(record["is_active"], "Ativo")
        self.assertEqual(record["stock"], "1429")
        self.assertEqual(record["total_stock_count"], "1429")
        self.assertEqual(record["real_balance"], "1429")
        self.assertEqual(record["supplier"], "OLINDA IMPORTACAO E COMERCIO LTDA")
        self.assertEqual(record["cnpj"], "45.871.536/0001-10")
        self.assertEqual(record["origin_state"], "MG")
        self.assertEqual(record["weight"], "600g")
        self.assertEqual(record["height"], "8.5cm")
        self.assertEqual(record["number_sales"], "")
        self.assertEqual(record["available_quantity"], 1429)
        self.assertEqual(record["api_updated_at"], "2026-12-05T11:35:35.827Z")

    def test_product_with_five_units_is_indisponivel_and_inactive(self):
        item = {**ITEM, "availableQuantity": 5}
        record = map_product(item, CATEGORIES)
        self.assertEqual(record["availability"], "INDISPONÍVEL")
        self.assertEqual(record["is_active"], "Inativo")

    def test_short_name_falls_back_to_sku(self):
        record = map_product({**ITEM, "name": "AB"}, CATEGORIES)
        self.assertEqual(record["name"], "Produto PTE-006")


if __name__ == "__main__":
    unittest.main()
