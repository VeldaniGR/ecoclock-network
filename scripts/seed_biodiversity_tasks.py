#!/usr/bin/env python3
"""
Seed de tareas de la campaña expedicion-hongos-tardios-invierno (temática biodiversity).

Uso (dentro del contenedor api, con PYTHONPATH=/app):
  python /app/scripts/seed_biodiversity_tasks.py --n 20
  python /app/scripts/seed_biodiversity_tasks.py --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
from datetime import datetime, timezone

from app.db.database import AsyncSessionLocal
from app.db.models import Task

THEME = "biodiversity"

# Unidades de trabajo de ESTA campaña (especies / taxones reales de hongos tardíos de invierno).
# id sin guiones. Todas verificables en GBIF / fuentes micológicas europeas.
UNITS = [
    {"id": "HYDNUMREPANDUM", "label": "Hydnum repandum (lengua de vaca / pie de cabrito)"},
    {"id": "HYDNUMRUFESCENS", "label": "Hydnum rufescens (lengua de vaca rojiza)"},
    {"id": "CANTHARELLUSCIBARIUS", "label": "Cantharellus cibarius (rebozuelo)"},
    {"id": "CANTHARELLUSTUBAEFORMIS", "label": "Cantharellus tubaeformis (rebozuelo tubular)"},
    {"id": "CRATERELLUSCORNUCOPIOIDES", "label": "Craterellus cornucopioides (trompeta de los muertos)"},
    {"id": "HYGROPHORUSMARZUOLUS", "label": "Hygrophorus marzuolus (seta de marzo)"},
    {"id": "TRICHOLOMAGAMBOSUM", "label": "Tricholoma gambosum (seta de San Jorge)"},
    {"id": "CALOCYBEAMBOSA", "label": "Calocybe gambosa (seta de San Jorge / perretxiko)"},
    {"id": "PLEUROTUSOSTREATUS", "label": "Pleurotus ostreatus (seta de ostra)"},
    {"id": "FLAMMULINAVELUTIPES", "label": "Flammulina velutipes (enoki / collybia de pie aterciopelado)"},
    {"id": "AURICULARIAURICULAJUDAE", "label": "Auricularia auricula-judae (oreja de Judas)"},
    {"id": "TREMELLAFOLIACEA", "label": "Tremella foliacea (tremella foliácea)"},
    {"id": "SARCOSCYPHA AUSTRIACA", "label": "Sarcoscypha austriaca (copa escarlata)"},
    {"id": "GYROMITRAESCULENTA", "label": "Gyromitra esculenta (falsa colmenilla)"},
    {"id": "MORCHELLAESCULENTA", "label": "Morchella esculenta (colmenilla)"},
    {"id": "HELLEBORELLA", "label": "Helleborella (grupo de ascomicetos invernales)"},
    {"id": "XEROMOPHALINA", "label": "Xeromphalina (hongos lignícolas de invierno)"},
    {"id": "ARMILLARIAMELLEA", "label": "Armillaria mellea (hongo de la miel)"},
    {"id": "PHOLIOTA", "label": "Pholiota (grupo Pholiota spp. de invierno)"},
    {"id": "GALERINA", "label": "Galerina (Galerina spp. – atención toxicidad)"},
    {"id": "MYCENA", "label": "Mycena (Mycena spp. de finales de otoño / invierno)"},
    {"id": "CLITOCYBE", "label": "Clitocybe (Clitocybe spp. invernales)"},
    {"id": "LEPIOTA", "label": "Lepiota (Lepiota spp. de invierno suave)"},
    {"id": "AGARICUS", "label": "Agaricus (Agaricus spp. de finales de temporada)"},
]


def make_payload(unit: dict, idx: int) -> dict:
    """Payload del tipo biodiversity según el contrato de la ficha. Devuelve un dict."""
    # Rotamos regiones europeas donde estas especies son documentadas
    regions = [
        "Mediterraneo",
        "Peninsula Iberica",
        "Europa Central",
        "Europa Atlantica",
        "Alpes",
        "Pirineos",
        "Europa del Norte",
    ]
    region = regions[idx % len(regions)]

    return {
        "type": "biodiversity",
        "subtype": "fungi",
        "version": 1,
        "unit_id": f"FUNGI-{unit['id']}-{idx:04d}",
        "taxon": unit["label"].split(" (")[0],  # nombre científico limpio
        "region": region,
        "params": {
            "metric": "presence_score",
            "method": "placeholder",
        },
        "description": (
            f"Presencia / score de {unit['label']} "
            f"en {region} (campaña hongos tardíos de invierno)."
        ),
    }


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
    parser = argparse.ArgumentParser(description="Seed tareas biodiversity")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-shuffle", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.n, args.dry_run, shuffle=not args.no_shuffle))
