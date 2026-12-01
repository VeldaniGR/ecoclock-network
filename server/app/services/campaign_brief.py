"""Ficha de campaña en Markdown para pasársela a un asistente de IA.

Incluye los datos de la campaña y el contrato técnico del proyecto (formato de las
tareas, cómo valida el servidor los resultados y la plantilla de los scripts), para
que el asistente genere los scripts de siembra y reposición sin hacer preguntas.
"""
from __future__ import annotations

_SEED_TEMPLATE = '''#!/usr/bin/env python3
"""
Seed de tareas de la campaña __SLUG__ (temática __THEME__).

Uso (dentro del contenedor api, con PYTHONPATH=/app):
  python /app/scripts/seed___THEME___tasks.py --n 20
  python /app/scripts/seed___THEME___tasks.py --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from datetime import datetime, timezone

from app.db.database import AsyncSessionLocal
from app.db.models import Task

THEME = "__THEME__"

# Unidades de trabajo de ESTA campaña (zonas, especies, parcelas...). Sin guiones en "id".
UNITS = [
    {"id": "unidad1", "label": "Descripción legible de la unidad 1"},
]


def make_payload(unit: dict, idx: int) -> dict:
    """Payload del tipo __TASK_TYPE__ según el contrato de la ficha. Devuelve un dict."""
    raise NotImplementedError


async def main(n: int, dry_run: bool, shuffle: bool) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # UTC sin zona horaria
    units = UNITS[:]
    if shuffle:
        random.shuffle(units)
    created = 0
    async with AsyncSessionLocal() as db:
        for i in range(n):
            unit = units[i % len(units)]
            payload = make_payload(unit, i)
            name = f"{THEME}-{unit['id']}-{i}-{int(now.timestamp())}"
            if dry_run:
                print(f"[dry-run] {name}")
                print(json.dumps(payload, indent=2)[:350], "...")
            else:
                db.add(Task(name=name, theme=THEME, payload=json.dumps(payload),
                            status="pending", created_at=now))
            created += 1
        if not dry_run:
            await db.commit()
    print(f"OK: {created} tareas {THEME} {'(dry-run)' if dry_run else 'insertadas'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed tareas __THEME__")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-shuffle", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.n, args.dry_run, shuffle=not args.no_shuffle))
'''

_REPLENISH_TEMPLATE = '''#!/usr/bin/env python3
"""
Reposición de la cola de la campaña __SLUG__ (temática __THEME__).

Si hay menos de --min-pending tareas pending de la temática, crea hasta --fill-to.

Uso (dentro del contenedor api, con PYTHONPATH=/app):
  python /app/scripts/replenish___THEME___queue.py --min-pending 8 --fill-to 20
  python /app/scripts/replenish___THEME___queue.py --dry-run

Cron (cada hora, en el host):
  0 * * * * cd /opt/ecoclock-network && docker compose exec -T -e PYTHONPATH=/app api \\
    python /app/scripts/replenish___THEME___queue.py --min-pending 8 --fill-to 20 \\
    >> /var/log/ecoclock-__THEME__-replenish.log 2>&1
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.db.database import AsyncSessionLocal
from app.db.models import Task
from seed___THEME___tasks import THEME, UNITS, make_payload  # mismo directorio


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
    parser = argparse.ArgumentParser(description="Reponer cola __THEME__")
    parser.add_argument("--min-pending", type=int, default=8)
    parser.add_argument("--fill-to", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.min_pending, args.fill_to, args.dry_run))
'''

_CONTRACT = '''## 3. Contrato técnico del proyecto

### 3.1 Tabla de tareas (`Task`)

Cada tarea es una fila con estos campos que debes rellenar:

| Campo | Valor |
|---|---|
| `name` | `{theme}-{id_unidad}-{n}-{timestamp}`. **Empieza siempre por la temática** y la temática no lleva guiones. |
| `theme` | La temática de la campaña, exactamente igual. |
| `payload` | **Texto** JSON (`json.dumps(dict)`). Ver 3.2. |
| `status` | `"pending"` |
| `created_at` | `datetime.now(timezone.utc).replace(tzinfo=None)` (UTC, sin zona horaria). |

Los demás campos (`user_id`, `assigned_at`, `completed_at`) los gestiona el servidor.

### 3.2 Payload según el tipo de tarea

Los clientes (GUI de escritorio y APK) **solo saben calcular los tipos de abajo**. Usa uno de ellos. Un tipo nuevo exigiría programar el cálculo en los clientes y su validador en el servidor: no lo inventes.

**`ndvi`** — índice de vegetación sobre una zona.
```json
{"type": "ndvi", "version": 1, "tile_id": "TEMA_ZONA_0",
 "datetime": "2026-12-01T10:00:00Z", "cloud_cover": 12.0,
 "bbox": {"min_lon": 15.3, "min_lat": 78.15, "max_lon": 15.9, "max_lat": 78.35, "crs": "EPSG:4326"},
 "aoi_label": "Nombre legible de la zona", "region": "region",
 "bands": {"red": 0.05, "nir": 0.20},
 "description": "Texto corto", "params": {"theme": "tema"}}
```
Resultado válido que devuelve el cliente: `{"type": "ndvi", "ndvi": <número entre -1 y 1>}`.

**`posidonia`** — superficie de pradera.
```json
{"type": "posidonia", "version": 1, "unit_id": "POS-0001", "region": "Illes Balears",
 "params": {"metric": "surface_m2", "method": "placeholder"}, "description": "Texto corto"}
```
Resultado válido: `{"type": "posidonia", "value": <número >= 0 y <= 1e9>, "metric": "surface_m2"}`.

**`biodiversity`** — riqueza o presencia de especies.
```json
{"type": "biodiversity", "subtype": "fungi", "version": 1, "unit_id": "FUNGI-0001",
 "taxon": "Boletus edulis", "region": "Mediterraneo",
 "params": {"metric": "presence_score", "method": "placeholder"}, "description": "Texto corto"}
```
Resultado válido: `{"type": "biodiversity", "value": <número entre 0 y 100000>, "metric": <params.metric o "species_richness">}`.

El servidor rechaza con 422 cualquier resultado que no cumpla esto (`validate_output.py`).

### 3.3 Mapa de impacto

Si la campaña tiene loseta (`tile_slug`), el servidor asigna un hexágono al usuario cuando el payload lleva un `bbox` (EPSG:4326) cuyo centroide cae dentro de la loseta. Hoy **solo existe la loseta `arctic`** (latitudes >= 60). Para otra loseta hay que programar antes su conversión de coordenadas a hexágono: no la inventes, avísalo en los supuestos.

### 3.4 Scripts que debes entregar

1. `/app/scripts/seed___THEME___tasks.py` — siembra inicial de tareas.
2. `/app/scripts/replenish___THEME___queue.py` — repone la cola (usa `make_payload` y `UNITS` del anterior).

Reglas:
- Sigue **exactamente** las plantillas de abajo; solo debes rellenar `UNITS` y `make_payload`.
- Las unidades deben ser **reales y verificables** (zonas, especies o parcelas que existan), con `id` sin guiones.
- Reparte las tareas entre muchas unidades distintas; no repitas el mismo payload en bucle.
- Tipo de tarea de esta campaña: __TASK_TYPE_TXT__. Cuenta de tareas objetivo: la cola debe poder cubrir la meta (__GOAL__) con margen.
- Los scripts se ejecutan dentro del contenedor `api` con `PYTHONPATH=/app`.

#### Plantilla `seed___THEME___tasks.py`
```python
__SEED__```

#### Plantilla `replenish___THEME___queue.py`
```python
__REPLENISH__```

### 3.5 Cómo comprobarlo
```bash
docker compose exec -T -e PYTHONPATH=/app api python /app/scripts/seed___THEME___tasks.py --dry-run
docker compose exec -T -e PYTHONPATH=/app api python /app/scripts/seed___THEME___tasks.py --n 20
docker compose exec db psql -U ecoclock -d ecoclock -c "SELECT status, count(*) FROM tasks WHERE theme = '__THEME__' GROUP BY 1;"
```

## 4. Qué debes devolver

1. Los dos scripts completos, en bloques de código separados.
2. Una lista corta de **supuestos** que hayas tenido que hacer (unidades elegidas y por qué, valores aproximados de las bandas, etc.).
3. Cualquier cosa de la campaña que **no se pueda implementar** con los tipos de tarea existentes.

**No hagas preguntas**: si falta un dato, haz un supuesto razonable y anótalo en el punto 2.
'''


def _fmt_dt(value: str | None) -> str:
    return (value or "—").replace("T", " ")[:16]


def build_brief(c: dict) -> str:
    """Ficha en Markdown de una campaña (c = dict de _serialize en admin_campaigns)."""
    theme = c.get("theme") or "SIN_TEMATICA_DEFINE_UNA"
    task_type = c.get("task_type")
    task_type_txt = f"`{task_type}`" if task_type else "cualquiera de los existentes (elige el que mejor encaje)"

    head = f"""# Ficha de campaña: {c['name']}

Documento para un asistente de IA. Léelo entero y entrega lo que se pide en el punto 4.

## 1. Qué es Eco'clock

Eco'clock Network es una red de cómputo distribuido para monitorización ambiental: los participantes ceden la capacidad de cálculo ociosa de su equipo para tareas de análisis de imágenes de satélite y biodiversidad. Una **campaña** (en el código, una *expedición*) agrupa las tareas de una temática durante un periodo, con una meta colectiva y una recompensa.

## 2. Datos de la campaña

| Dato | Valor |
|---|---|
| Nombre | {c['name']} |
| Identificador (slug) | `{c['slug']}` |
| Descripción | {c.get('description') or '— (no definida)'} |
| Temática (`theme`) | `{theme}` |
| Tipo de tarea | {task_type_txt} |
| Loseta del mapa (`tile_slug`) | {('`' + c['tile_slug'] + '`') if c.get('tile_slug') else '— (ninguna)'} |
| Meta (tareas) | {c['goal_value']} |
| Fechas | {_fmt_dt(c.get('starts_at'))} → {_fmt_dt(c.get('ends_at'))} (UTC) |
| Marco de recompensa | {c.get('reward_frame') or '—'} |
| Estado | {c.get('status')} |
| Tareas en cola de la temática | {c.get('queue_pending')} |

"""
    body = (
        _CONTRACT
        .replace("__SEED__", _SEED_TEMPLATE)
        .replace("__REPLENISH__", _REPLENISH_TEMPLATE)
        .replace("__THEME__", theme)
        .replace("__SLUG__", c["slug"])
        .replace("__TASK_TYPE_TXT__", task_type_txt)
        .replace("__TASK_TYPE__", task_type or "ndvi | posidonia | biodiversity")
        .replace("__GOAL__", str(c["goal_value"]))
    )
    return head + body
