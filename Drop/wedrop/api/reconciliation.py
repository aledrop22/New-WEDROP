"""Reconciliação de saldo (função pura, sem I/O).

Ideia: o saldo atual (availableQuantity) é a verdade. Entre duas leituras, o saldo deve variar
exatamente pelas movimentações ocorridas. Quando o histórico visível (máximo 10) não explica a
diferença, a diferença vira movimentação `reconciliacao_saldo`, sem hora exata.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..storage.stock_events import SALE_KIND, STOCK_IN_KIND
from .history import BRT

HISTORY_WINDOW = 10
RECONCILED_SOURCE = "reconciliacao_saldo"
OVERFLOW_ERROR = "window_overflow_reconciled"
MISMATCH_ERROR = "stock_mismatch"


@dataclass
class Outcome:
    """Resultado da reconciliação de um produto para uma leitura bem-sucedida."""

    state: dict[str, Any]
    reconciliation_events: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    visible_sales: int = 0
    visible_restocks: int = 0
    recovered_sales: int = 0
    recovered_restocks: int = 0
    saturated: bool = False
    stock_changed: bool = False


def _dt(text: str | None) -> datetime | None:
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=BRT)


def _event_key(product_id: str, kind: str, checked_marker: str, stock: int, quantity: int) -> str:
    """ID estável da transição: a mesma leitura reprocessada gera o mesmo ID (sem duplicar)."""
    raw = "|".join([product_id, RECONCILED_SOURCE, kind, checked_marker, str(stock), str(quantity)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def reconcile(
    product_id: str,
    previous: dict[str, Any] | None,
    events: list[dict[str, Any]],
    current_stock: int,
    checked_at: datetime,
    api_updated_at: str = "",
) -> Outcome:
    """Compara o saldo atual com o anterior e as movimentações visíveis.

    previous: linha de product_stock_state da leitura anterior (None = primeira leitura).
    events: registros de api_event_records (qualquer ordem).
    """
    checked_at = checked_at if checked_at.tzinfo else checked_at.replace(tzinfo=BRT)
    checked_iso = checked_at.isoformat(timespec="seconds")
    ordered = sorted(events, key=lambda e: _dt(e["event_at"]))
    previous_event = _dt(previous.get("last_event_at")) if previous else None
    if previous is None:
        new_events = ordered
    else:
        new_events = [e for e in ordered if previous_event is None or _dt(e["event_at"]) > previous_event]

    # Estado de reposição e de vendas desde a última reposição (somente movimentações visíveis)
    if previous is None:
        sold = 0
        restock_at, restock_qty, high = None, None, False
    else:
        sold = int(previous.get("sold_since_restock") or 0)
        restock_at = previous.get("last_restock_at")
        restock_qty = previous.get("last_restock_qty")
        high = bool(previous.get("is_high_velocity"))

    visible_sales = visible_restocks = 0
    had_restock = False
    for event in new_events:
        if event["event_kind"] == STOCK_IN_KIND:
            sold = 0
            restock_at, restock_qty = event["event_at"], int(event["quantity"])
            visible_restocks += int(event["quantity"])
            had_restock = True
        elif event["event_kind"] == SALE_KIND:
            sold += int(event["quantity"])
            visible_sales += int(event["quantity"])

    newest = max((_dt(e["event_at"]) for e in ordered), default=None)
    last_event = max((d for d in (previous_event, newest) if d is not None), default=None)

    outcome = Outcome(state={}, visible_sales=visible_sales, visible_restocks=visible_restocks)
    previous_stock = int(previous["last_stock"]) if previous else current_stock
    outcome.stock_changed = previous is None or previous_stock != current_stock

    if previous is not None:
        oldest = min((_dt(e["event_at"]) for e in ordered), default=None)
        # Janela cheia e mais nova que a última leitura: pode haver movimentação escondida.
        outcome.saturated = len(ordered) >= HISTORY_WINDOW and (
            previous_event is None or (oldest is not None and oldest > previous_event)
        )
        expected = previous_stock + visible_restocks - visible_sales
        marker = str(previous.get("last_checked_at") or "primeira_leitura")
        if expected > current_stock:
            missing = expected - current_stock
            outcome.recovered_sales = missing
            outcome.reconciliation_events.append(
                _reconciled_event(product_id, "SAÍDA", SALE_KIND, missing, checked_iso,
                                  _event_key(product_id, SALE_KIND, marker, current_stock, missing))
            )
            sold += missing
            high = True if outcome.saturated else high
            outcome.alerts.append(
                _alert(
                    OVERFLOW_ERROR if outcome.saturated else MISMATCH_ERROR,
                    product_id,
                    previous_stock,
                    current_stock,
                    visible_sales,
                    {"vendas_recuperadas": missing},
                    outcome.saturated,
                    checked_iso,
                    api_updated_at,
                )
            )
        elif current_stock > expected:
            missing = current_stock - expected
            outcome.recovered_restocks = missing
            outcome.reconciliation_events.append(
                _reconciled_event(product_id, "ENTRADA", STOCK_IN_KIND, missing, checked_iso,
                                  _event_key(product_id, STOCK_IN_KIND, marker, current_stock, missing))
            )
            restock_at, restock_qty = checked_iso, missing
            sold = 0
            had_restock = True
            outcome.alerts.append(
                _alert(MISMATCH_ERROR, product_id, previous_stock, current_stock, visible_sales,
                       {"reposicoes_recuperadas": missing}, outcome.saturated, checked_iso, api_updated_at)
            )
        # Reposição (vista ou reconciliada) reinicia a contagem do lote; sem reposição, a janela
        # cheia marca alto giro.
        high = outcome.saturated if had_restock else (high or outcome.saturated)
    else:
        high = False

    outcome.state = {
        "product_id": product_id,
        "last_stock": current_stock,
        "last_api_updated_at": api_updated_at or None,
        "last_checked_at": checked_iso,
        "last_event_at": last_event.isoformat(timespec="seconds") if last_event else None,
        "last_restock_at": restock_at,
        "last_restock_qty": restock_qty,
        "sold_since_restock": sold,
        "is_high_velocity": high,
        "updated_at": checked_iso,
    }
    return outcome


def _reconciled_event(
    product_id: str, movement: str, kind: str, quantity: int, at_iso: str, event_id: str
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "product_id": product_id,
        "movement_type": movement,
        "event_kind": kind,
        "quantity": quantity,
        "event_at": at_iso,
        "event_at_raw": at_iso,
        "nf_key": "",
        "source": RECONCILED_SOURCE,
        "recorded_at": at_iso,
        "scraped_at": at_iso,
    }


def _alert(
    error_type: str,
    product_id: str,
    previous_stock: int,
    current_stock: int,
    visible_sales: int,
    extra: dict[str, Any],
    saturated: bool,
    checked_iso: str,
    api_updated_at: str,
) -> dict[str, Any]:
    details = {
        "saldo_anterior": previous_stock,
        "saldo_atual": current_stock,
        "vendas_visiveis": visible_sales,
        "saturado": saturated,
        "api_updated_at": api_updated_at,
        "verificado_em": checked_iso,
    }
    details.update(extra)
    if "vendas_recuperadas" in details:
        details["vendas_recuperadas"] = int(details["vendas_recuperadas"])
    return {
        "product_id": product_id,
        "error_type": error_type,
        "error_message": (
            "Vendas fora da janela de 10 movimentações recuperadas pelo saldo."
            if error_type == OVERFLOW_ERROR
            else "Diferença de saldo sem explicação no histórico visível."
        ),
        "details_json": details,
        "attempts": 1,
        "resolved": False,
    }
