"""Movimentações da API -> registros de wedrop_stock_events (funções puras).

O ID é calculado com a mesma função usada desde o início (stock_events.event_fingerprint) e com o
mesmo texto de data/quantidade do histórico do site. Assim, movimentações já gravadas pelo DOM
têm o mesmo event_id e não são duplicadas (validado: 912 de 912 casos já existentes).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..storage.stock_events import SALE_KIND, STOCK_IN_KIND, OTHER_KIND, event_fingerprint

# America/Sao_Paulo não tem horário de verão desde 2019: UTC-03:00 fixo.
BRT = timezone(timedelta(hours=-3), name="America/Sao_Paulo")
DATE_TEXT_FORMAT = "%d/%m/%Y, %H:%M:%S"

# Tipo da API -> (texto do movimento como o site mostra, tipo do evento, sinal da quantidade)
MOVEMENT_TYPES: dict[str, tuple[str, str, int]] = {
    "S": ("SAÍDA", SALE_KIND, -1),
    "E": ("ENTRADA", STOCK_IN_KIND, 1),
    "B": ("AJUSTE", OTHER_KIND, 1),
}
DIRECT_SOURCE = "historico"


def parse_api_datetime(value: str) -> datetime:
    """Data da API (UTC, sufixo 'Z') como datetime com fuso."""
    text = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def to_brt(value: datetime) -> datetime:
    return value.astimezone(BRT)


def brt_date_text(value: datetime) -> str:
    """Data no formato do site: 'DD/MM/AAAA, HH:MM:SS' (horário de São Paulo)."""
    return to_brt(value).strftime(DATE_TEXT_FORMAT)


def signed_quantity_text(sign: int, quantity: int) -> str:
    return f"{'-' if sign < 0 else '+'}{quantity} unidades"


def api_event_records(product_id: str, rows: list[dict[str, Any]], captured_at: str) -> list[dict[str, Any]]:
    """Linhas do stock-history -> registros prontos para wedrop_stock_events."""
    records = []
    for row in rows:
        api_type = str(row.get("type") or "").strip()
        movement, kind, sign = MOVEMENT_TYPES.get(api_type, (api_type or "DESCONHECIDO", OTHER_KIND, 1))
        quantity = abs(int(row.get("totalQuantity") or 0))
        created = to_brt(parse_api_datetime(str(row["createdAt"])))
        date_text = created.strftime(DATE_TEXT_FORMAT)
        nf_key = str(row.get("invoiceKey") or "").strip()
        event_id = event_fingerprint(
            product_id,
            {
                "type": movement,
                "quantity": signed_quantity_text(sign, quantity),
                "date": date_text,
                "nf_key": nf_key,
            },
        )
        records.append(
            {
                "event_id": event_id,
                "product_id": product_id,
                "movement_type": movement,
                "event_kind": kind,
                "quantity": quantity,
                "event_at": created.isoformat(timespec="seconds"),
                "event_at_raw": date_text,
                "nf_key": nf_key,
                "recorded_at": captured_at,
                "source": DIRECT_SOURCE,
                "scraped_at": captured_at,
            }
        )
    return records
