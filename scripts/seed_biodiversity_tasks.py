#!/usr/bin/env python3
"""
Seed de tareas de la campaña expedicion-hongos-tardios-invierno (temática biodiversity).
Payload preparado para consulta real a GBIF desde el cliente.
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

# AOIs reales para la loseta fungi (Europa)
AOIS = {
    "mediterraneo": {
        "min_lon": -6.0, "min_lat": 36.0,
        "max_lon": 18.0, "max_lat": 45.0,
        "label": "Mediterraneo",
    },
    "peninsula_iberica": {
        "min_lon": -9.5, "min_lat": 36.0,
        "max_lon": 3.5, "max_lat": 43.8,
        "label": "Peninsula Iberica",
    },
    "europa_central": {
        "min_lon": 5.0, "min_lat": 46.0,
        "max_lon": 20.0, "max_lat": 52.0,
        "label": "Europa Central",
    },
    "atlantica": {
        "min_lon": -10.0, "min_lat": 43.0,
        "max_lon": 2.0, "max_lat": 51.0,
        "label": "Europa Atlantica",
    },
    "alpes": {
        "min_lon": 5.5, "min_lat": 44.5,
        "max_lon": 15.0, "max_lat": 48.0,
        "label": "Alpes",
    },
    "pirineos": {
        "min_lon": -2.0, "min_lat": 42.0,
        "max_lon": 3.5, "max_lat": 43.5,
        "label": "Pirineos",
    },
    "europa_norte": {
        "min_lon": 5.0, "min_lat": 55.0,
        "max_lon": 30.0, "max_lat": 70.0,
        "label": "Europa del Norte",
    },
}

# Taxones reales de hongos tardíos / invernales
UNITS = [
    {"id": "HYDNUMREPANDUM", "taxon": "Hydnum repandum"},
    {"id": "HYDNUMRUFESCENS", "taxon": "Hydnum rufescens"},
    {"id": "CANTHARELLUSCIBARIUS", "taxon": "Cantharellus cibarius"},
    {"id": "CANTHARELLUSTUBAEFORMIS", "taxon": "Cantharellus tubaeformis"},
    {"id": "CRATERELLUSCORNUCOPIOIDES", "taxon": "Craterellus cornucopioides"},
    {"id": "HYGROPHORUSMARZUOLUS", "taxon": "Hygrophorus marzuolus"},
    {"id": "CALOCYBEGAMBOSA", "taxon": "Calocybe gambosa"},
    {"id": "PLEUROTUSOSTREATUS", "taxon": "Pleurotus ostreatus"},
    {"id": "FLAMMULINAVELUTIPES", "taxon": "Flammulina velutipes"},
    {"id": "AURICULARIAURICULAJUDAE", "taxon": "Auricularia auricula-judae"},
    {"id": "SARCOSCYPHAAUSTRIACA", "taxon": "Sarcoscypha austriaca"},
    {"id": "MORCHELLAESCULENTA", "taxon": "Morchella esculenta"},
    {"id": "GYROMITRAESCULENTA", "taxon": "Gyromitra esculenta"},
    {"id": "ARMILLARIAMELLEA", "taxon": "Armillaria mellea"},
    {"id": "XEROMOPHALINA", "taxon": "Xeromphalina"},
    {"id": "MYCENA", "taxon": "Mycena"},
    {"id": "CLITOCYBE", "taxon": "Clitocybe"},
    {"id": "PHOLIOTA", "taxon": "Pholiota"},
    {"id": "GALERINA", "taxon": "Galerina"},
    {"id": "AGARICUS", "taxon": "Agaricus"},
]


def make_payload(unit: dict, idx: int) -> dict:
    """Payload biodiversity listo para consulta real a GBIF."""
    aoi_keys = list(AOIS.keys())
    aoi = AOIS[aoi_keys[idx % len(aoi_keys)]]

    return {
        "type": "biodiversity",
        "subtype": "fungi",
        "version": 1,
        "unit_id": f"FUNGI-{unit['id']}-{idx:04d}",
        "taxon": unit["taxon"],
        "region": aoi["label"],
        "bbox": {
            "min_lon": aoi["min_lon"],
            "min_lat": aoi["min_lat"],
            "max_lon": aoi["max_lon"],
            "max_lat": aoi["max_lat"],
            "crs": "EPSG:4326",
        },
        "source": {
            "name": "gbif",
            "api": "https://api.gbif.org/v1",
            "endpoint": "/occurrence/search",
            "year_from": 2006,
            "year_to": 2026,
        },
        "params": {
            "metric": "presence_score",
            "method": "gbif_occurrence_count",
            "has_coordinate": True,
            "limit": 300,
            "max_records": 3000,
        },
        "description": (
            f"Presencia de {unit['taxon']} en {aoi['label']} "
            f"(últimos 20 años – GBIF)."
        ),
    }


async def main(n: int, dry_run: bool, shuffle: bool) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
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
                print(json.dumps(payload, indent=2)[:400], "...")
            else:
                db.add(Task(
                    name=name,
                    theme=THEME,
                    payload=json.dumps(payload),
                    status="pending",
                    created_at=now,
                ))
            created += 1

        if not dry_run:
            await db.commit()

    print(f"OK: {created} tareas {THEME} {'(dry-run)' if dry_run else 'insertadas'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed tareas biodiversity + GBIF")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-shuffle", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.n, args.dry_run, shuffle=not args.no_shuffle))
