#!/usr/bin/env python3
"""Importa tareas desde un JSONL generado por `seed_chip_tasks.py --export`.

No necesita rasterio ni numpy: solo la base de datos de la app. Pensado para el contenedor api.
Antes de insertar valida cada linea (tipo, version, input_hash y chip_data de las tareas por
chip, hash de mascara si la hay) y se niega a insertar si algo no cuadra.

Uso (dentro del contenedor api):
  python /tmp/import_tasks_jsonl.py /tmp/tasks.jsonl --dry-run
  python /tmp/import_tasks_jsonl.py /tmp/tasks.jsonl
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone

ALLOWED_TYPES = {"ndvi", "posidonia"}


def check_line(n: int, rec: dict) -> list[str]:
    errs = []
    for k in ("name", "payload"):
        if k not in rec:
            errs.append(f"linea {n}: falta {k}")
    if errs:
        return errs
    p = rec["payload"]
    name = rec["name"]
    if p.get("type") not in ALLOWED_TYPES:
        errs.append(f"{name}: type {p.get('type')!r} no permitido en este importador")
    if p.get("version") != 2 or not p.get("chip"):
        errs.append(f"{name}: no es una tarea por chip (version 2)")
    if not p.get("input_hash") or len(p["input_hash"]) != 64:
        errs.append(f"{name}: input_hash ausente o invalido")
    if not p.get("chip_data"):
        errs.append(f"{name}: sin chip_data (la APK no lee COG)")
    if p.get("mask") and not p["mask"].get("hash"):
        errs.append(f"{name}: mascara sin hash")
    if (p.get("mask") or {}).get("source") == "synthetic":
        errs.append(f"{name}: mascara SINTETICA, no se importa")
    if p.get("type") == "posidonia" and not rec.get("theme"):
        errs.append(f"{name}: posidonia sin theme")
    return errs


def load(path: str) -> list[dict]:
    recs, errs, seen = [], [], set()
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            rec = json.loads(line)
            errs += check_line(n, rec)
            if rec.get("name") in seen:
                errs.append(f"linea {n}: nombre repetido {rec['name']}")
            seen.add(rec.get("name"))
            recs.append(rec)
    if errs:
        print("ERRORES, no se inserta nada:")
        for e in errs:
            print("  -", e)
        sys.exit(1)
    return recs


async def insert(recs: list[dict]) -> int:
    from sqlalchemy import select
    from app.db.database import AsyncSessionLocal
    from app.db.models import Task

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    created = 0
    async with AsyncSessionLocal() as db:
        for rec in recs:
            if (await db.execute(select(Task).where(Task.name == rec["name"]))).scalar_one_or_none():
                print(f"  skip (ya existe): {rec['name']}")
                continue
            db.add(Task(name=rec["name"], theme=rec.get("theme"),
                        payload=json.dumps(rec["payload"], separators=(",", ":")),
                        status="pending", created_at=now,
                        required_confirmations=rec.get("required_confirmations", 3)))
            created += 1
        await db.commit()
    return created


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    recs = load(args.path)
    kinds = {}
    for r in recs:
        kinds[r["payload"]["type"]] = kinds.get(r["payload"]["type"], 0) + 1
    print(f"{len(recs)} tareas validas: {kinds}")
    if args.dry_run:
        print("(dry-run) nada insertado")
        return 0
    print(f"OK: {asyncio.run(insert(recs))} tareas insertadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
