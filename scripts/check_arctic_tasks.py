#!/usr/bin/env python3
"""Revisa las tareas arctic_ice sembradas: recalcula cada una con la referencia del servidor.

Solo lee la base de datos. Sirve para ver cuantas tareas tienen hielo de verdad (las de
0 km2 no aportan informacion) y para comprobar que la referencia funciona con payloads reales.

Uso (dentro del contenedor api):
  docker compose cp scripts/check_arctic_tasks.py api:/tmp/
  docker compose exec -e PYTHONPATH=/app api python /tmp/check_arctic_tasks.py
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from app.db.database import AsyncSessionLocal
from app.db.models import Task
from app.services.arctic_ice import compute


async def main() -> None:
    async with AsyncSessionLocal() as db:
        tasks = (await db.execute(
            select(Task).where(Task.task_type == "arctic_ice").order_by(Task.id))).scalars().all()
    rows, bad = [], 0
    for t in tasks:
        p = t.payload if isinstance(t.payload, dict) else json.loads(t.payload)
        try:
            o = compute(p)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"  ERROR {t.name}: {e}")
            continue
        rows.append((t.name, t.status, t.verification_status, p.get("date"),
                     o["valid_fraction"], o["ice_area_km2"], o["ice_extent_km2"]))
    print(f"{len(tasks)} tareas arctic_ice, {bad} con error\n")
    print(f"{'tarea':<48} {'estado':<9} {'verif':<9} {'fecha':<11} {'validas':>7} {'area km2':>10} {'ext km2':>9}")
    for r in rows:
        print(f"{r[0]:<48} {r[1]:<9} {r[2]:<9} {str(r[3]):<11} {r[4]:>7.2f} {r[5]:>10.1f} {r[6]:>9.1f}")
    zero = [r for r in rows if r[5] == 0]
    print(f"\n{len(zero)} tareas con 0 km2 de hielo (sin informacion): "
          + ", ".join(r[0].replace('arctic-ice-', '') for r in zero))


if __name__ == "__main__":
    asyncio.run(main())
