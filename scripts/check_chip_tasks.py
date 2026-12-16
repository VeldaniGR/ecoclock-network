#!/usr/bin/env python3
"""Resuelve en local las tareas NDVI por chip ya insertadas, sin red ni usuarios.

Para cada tarea: carga el payload de la base, calcula con client/chip_ndvi.py (usa los
píxeles de `chip_data`; comprueba antes el hash), pasa el resultado por el validador del
servidor y por is_real_output. No escribe nada en la base.

Uso (desde server/, con el venv activo):
  python ../scripts/check_chip_tasks.py
  python ../scripts/check_chip_tasks.py --name ndvi-chip-31TDG-20260526-r26c21
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "server", ROOT / "scripts"):
    sys.path.insert(0, str(p))


def _chip_ndvi():
    try:
        from client import chip_ndvi
    except ImportError:
        import chip_ndvi
    return chip_ndvi


def check_payload(payload: dict):
    """(output del cliente, output validado, ¿cuenta como real?)."""
    from app.services.validate_output import validate_output
    from app.services.verification import is_real_output

    out = _chip_ndvi().compute(payload)
    validated = validate_output(payload, out)
    return out, validated, is_real_output(payload, validated)


async def load_tasks(name: str | None):
    from sqlalchemy import select
    from app.db.database import AsyncSessionLocal
    from app.db.models import Task

    q = select(Task).where(Task.task_type == "ndvi", Task.name.like("ndvi-chip-%"))
    if name:
        q = q.where(Task.name == name)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(q.order_by(Task.id))).scalars().all()
        return [(t.id, t.name, t.theme, json.loads(t.payload)) for t in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--name", help="solo esta tarea")
    args = ap.parse_args(argv)

    tasks = asyncio.run(load_tasks(args.name))
    if not tasks:
        print("No hay tareas de chip NDVI en la base.")
        return 1
    bad = 0
    print(f"{'id':>4}  {'tarea':34} {'theme':7} {'ndvi':>7} {'válidos':>8}  validador  real")
    for tid, name, theme, payload in tasks:
        try:
            out, _, real = check_payload(payload)
            ok = real and out["input_hash"] == payload["input_hash"]
            bad += not ok
            print(f"{tid:>4}  {name:34} {theme or '-':7} {out['ndvi']:>7.4f} "
                  f"{out['n_valid']:>8}  ok         {'si' if real else 'NO'}")
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"{tid:>4}  {name:34} {theme or '-':7} ERROR {type(e).__name__}: {e}")
    print(f"\nProblemas: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
