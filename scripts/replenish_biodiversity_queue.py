#!/usr/bin/env python3
"""
Reposición de la cola de la campaña expedicion-hongos-tardios-invierno (temática biodiversity).

Si hay menos de --min-pending tareas pending de la temática, crea hasta --fill-to.

Uso (dentro del contenedor api, con PYTHONPATH=/app):
  python /app/scripts/replenish_biodiversity_queue.py --min-pending 8 --fill-to 20
  python /app/scripts/replenish_biodiversity_queue.py --dry-run

Cron (cada hora, en el host):
  0 * * * * cd /opt/ecoclock-network && docker compose exec -T -e PYTHONPATH=/app api \
    python /app/scripts/replenish_biodiversity_queue.py --min-pending 8 --fill-to 20 \
    >> /var/log/ecoclock-biodiversity-replenish.log 2>&1
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.db.database import AsyncSessionLocal
from app.db.models import Task
from seed_biodiversity_tasks import THEME, UNITS, make_payload  # mismo directorio


async def main(min_pending: int, fill_to: int, dry_run: bool) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with AsyncSessionLocal() as db:
        pending = (
            await db.execute(
                select(func.count()).select_from(Task)
                .where(Task.status == "pending", Task.theme == THEME)
            )
        ).scalar() or 0
        print(f"Pendientes de {THEME}: {pending}")
        if pending >= min_pending:
            print("Cola suficiente")
            return
        to_create = max(fill_to - pending, 0)
        for i in range(to_create):
            unit = UNITS[i % len(UNITS)]
            name = f"{THEME}-{unit['id']}-{i}-{int(now.timestamp())}"
            if dry_run:
                print(f"[dry-run] {name}")
                continue
            db.add(Task(name=name, theme=THEME, payload=json.dumps(make_payload(unit, i)),
                        status="pending", created_at=now))
        if not dry_run:
            await db.commit()
    print(f"OK: {to_create} tareas {'(dry-run)' if dry_run else 'creadas'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Reponer cola biodiversity")
    parser.add_argument("--min-pending", type=int, default=8)
    parser.add_argument("--fill-to", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.min_pending, args.fill_to, args.dry_run))
