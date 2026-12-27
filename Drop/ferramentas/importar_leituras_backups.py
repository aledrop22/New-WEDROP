"""Extrai as leituras de estoque (stock_history) de todos os backups em dados/backups
e compara com wedrop_stock_events no Supabase, gravando o que estiver faltando.

Uso:
    python ferramentas/importar_leituras_backups.py          # só relatório (dry-run)
    python ferramentas/importar_leituras_backups.py --gravar # grava as faltantes
"""

from __future__ import annotations

import gzip
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wedrop.api.supabase_io import SupabaseApi
from wedrop.storage.stock_events import (
    classify_movement,
    event_fingerprint,
    parse_event_datetime,
    parse_quantity,
)

BACKUP_DIR = Path(__file__).resolve().parent.parent / "dados" / "backups"


def iter_backup_lines(path: Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def captured_at(rec: dict) -> str:
    """Momento em que a leitura foi feita (melhor campo disponível)."""
    for key in ("scrape_time", "lido_em"):
        value = str(rec.get(key) or "").strip()
        if not value:
            continue
        parsed = parse_event_datetime(value) or _parse_iso(value)
        if parsed:
            return parsed.isoformat(timespec="seconds")
    return ""


def _parse_iso(value: str):
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def collect_events() -> dict[str, dict]:
    """event_id -> registro, união de todos os backups (dedup pelo fingerprint)."""
    events: dict[str, dict] = {}
    files = sorted(
        p for p in BACKUP_DIR.iterdir()
        if p.name.startswith("data_backup") and p.suffix in (".gz", ".json")
    )
    print(f"{len(files)} arquivo(s) de backup encontrados.")
    for path in files:
        before = len(events)
        for rec in iter_backup_lines(path):
            pid = str(rec.get("product_id") or "")
            if not pid:
                continue
            stamp = captured_at(rec)
            for ev in rec.get("stock_history") or []:
                if not str(ev.get("date") or "").strip():
                    continue
                eid = event_fingerprint(pid, ev)
                if eid in events:
                    continue
                raw_date = str(ev.get("date", "")).strip()
                parsed = parse_event_datetime(raw_date)
                movement = str(ev.get("type", "")).strip()
                events[eid] = {
                    "event_id": eid,
                    "product_id": pid,
                    "movement_type": movement,
                    "event_kind": classify_movement(movement),
                    "quantity": parse_quantity(str(ev.get("quantity", ""))),
                    "event_at": parsed.isoformat(timespec="seconds") if parsed else None,
                    "event_at_raw": raw_date,
                    "nf_key": str(ev.get("nf_key", "")).strip(),
                    "recorded_at": stamp or "2026-10-12T00:00:00-03:00",
                    "source": "historico",
                    "scraped_at": stamp or None,
                }
        print(f"  {path.name}: +{len(events) - before} evento(s) novo(s) (total {len(events)})")
    return events


def main() -> int:
    gravar = "--gravar" in sys.argv
    events = collect_events()
    print(f"Total de leituras únicas nos backups: {len(events)}")

    sb = SupabaseApi.from_environment()
    existing = {
        row["event_id"]
        for row in sb.fetch_all("wedrop_stock_events", "event_id", "event_id.asc")
    }
    product_ids = {
        row["product_id"]
        for row in sb.fetch_all("wedrop_products", "product_id", "product_id.asc")
    }
    print(f"Supabase: {len(existing)} eventos, {len(product_ids)} produtos.")

    missing = [e for eid, e in events.items() if eid not in existing]
    orphans = [e for e in missing if e["product_id"] not in product_ids]
    insertable = [e for e in missing if e["product_id"] in product_ids]
    print(f"Faltando no Supabase: {len(missing)} ({len(orphans)} de produtos fora do catálogo atual).")

    if not gravar:
        print("Dry-run: nada gravado. Rode com --gravar para inserir.")
        return 0

    for start in range(0, len(insertable), 200):
        sb.upsert(
            "wedrop_stock_events",
            insertable[start : start + 200],
            "event_id",
            ignore_duplicates=True,
        )
        print(f"  gravados {min(start + 200, len(insertable))}/{len(insertable)}")
    print("Importação concluída.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
