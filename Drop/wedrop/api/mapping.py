"""Item do catálogo da API -> registro de produto no formato já gravado no banco (funções puras)."""

from __future__ import annotations

from typing import Any

from ..names import clean_product_name
from ..storage.product_status import status_from_availability

PRODUCT_URL = "https://dash.wedrop.com.br/catalog/{product_id}"
AVAILABLE = "DISPONÍVEL"
UNAVAILABLE = "INDISPONÍVEL"
# Limite do selo no site (constante `xPt` do painel): até 5 unidades o selo mostra INDISPONÍVEL.
RESERVED_LIMIT = 5
_PRICE_NBSP = " "


def stock_value(item: dict[str, Any]) -> int:
    """Saldo do produto e base do selo: availableQuantity.

    Verificado ao vivo na página do produto: o selo segue este campo (ex.: 11 unidades com
    publishBand 5 aparece DISPONÍVEL). publishBand e sellerStock não definem o selo do catálogo.
    """
    return _int(item.get("availableQuantity"))


def availability_from_stock(stock: int) -> str:
    return AVAILABLE if stock > RESERVED_LIMIT else UNAVAILABLE


def format_price(value: Any) -> str:
    """Preço no formato do site: 'R$\\xa09,99' (milhar com ponto, centavos com vírgula)."""
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    text = f"{number:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R${_PRICE_NBSP}{text}"


def format_measure(value: Any, unit: str) -> str:
    """Peso e medidas como o site mostra: '600g', '8.5cm'. Vazio quando não há valor."""
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number == 0:
        return ""
    text = str(int(number)) if number.is_integer() else f"{number:g}"
    return f"{text}{unit}"


def top_level_category(category_id: Any, categories_by_id: dict[str, dict[str, Any]]) -> str:
    """Nome da categoria de topo (sobe pelo parentId). Vazio se a categoria não existir."""
    seen: set[str] = set()
    current = str(category_id) if category_id is not None else ""
    name = ""
    while current and current in categories_by_id and current not in seen:
        seen.add(current)
        category = categories_by_id[current]
        name = str(category.get("name") or "").strip()
        parent = category.get("parentId")
        if parent is None or str(parent) == "":
            break
        current = str(parent)
    return name


def map_product(
    item: dict[str, Any],
    categories_by_id: dict[str, dict[str, Any]],
    description: str = "",
    cnpj: str = "",
) -> dict[str, Any]:
    """Registro completo do produto. `description` e `cnpj` vêm do detalhe (ou do registro anterior)."""
    product_id = str(item["id"])
    supplier_corp = item.get("suplierCorporate") or {}
    supplier_name = str(supplier_corp.get("corporateName") or (item.get("suplier") or {}).get("name") or "").strip()
    category_obj = item.get("category") or {}
    category = top_level_category(item.get("categoryId"), categories_by_id) or str(category_obj.get("name") or "").strip()

    sku = str(item.get("sku") or "").strip()
    name = clean_product_name(str(item.get("name") or ""), description)
    if len(name) < 3:
        name = f"Produto {sku}" if sku else f"Produto {product_id} ({category})"

    stock = stock_value(item)
    availability = availability_from_stock(stock)
    available_quantity = _int(item.get("availableQuantity"))
    sold = item.get("soldQuantity")

    return {
        "product_id": product_id,
        "name": name,
        "category": category,
        "url": PRODUCT_URL.format(product_id=product_id),
        "sku": sku,
        "ean": str(item.get("ean") or "").strip(),
        "price": format_price(item.get("price")),
        "availability": availability,
        "stock": str(stock),
        "total_stock_count": str(available_quantity),
        "real_balance": str(available_quantity),
        "is_active": status_from_availability(availability),
        "supplier": supplier_name,
        "cnpj": cnpj,
        "origin_state": str(supplier_corp.get("state") or "").strip(),
        "ncm": str(item.get("ncm") or "").strip(),
        "weight": format_measure(item.get("weight"), "g"),
        "height": format_measure(item.get("height"), "cm"),
        "width": format_measure(item.get("width"), "cm"),
        "length": format_measure(item.get("length"), "cm"),
        "description": description,
        "number_sales": str(int(sold)) if isinstance(sold, (int, float)) and not isinstance(sold, bool) else "",
        "available_quantity": available_quantity,
        "api_updated_at": str(item.get("updatedAt") or ""),
        "supplier_corporate_id": str(item.get("suplierCorporateId") or ""),
    }


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
