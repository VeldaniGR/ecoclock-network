#!/usr/bin/env python3
"""Seed de tareas de hielo marino del Ártico con datos REALES de Copernicus Marine.

Descarga (en el servidor) la concentración de hielo 'sic' de una zona y un día, y la
incluye en el payload (unas decenas de KB). Los clientes solo calculan: no necesitan
credenciales ni el toolbox.

Requisitos: `copernicusmarine` instalado y COPERNICUSMARINE_SERVICE_USERNAME / _PASSWORD en el entorno.

Uso (dentro del contenedor api):
  python /app/scripts/seed_arctic_ice_tasks.py --dry-run
  python /app/scripts/seed_arctic_ice_tasks.py --n 10
  python /app/scripts/seed_arctic_ice_tasks.py --date 2026-12-08 --days 3
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from seed_arctic_tasks import ARCTIC_AOIS  # noqa: E402  (mismas zonas que el seed antiguo)

DATASET_ID = "cmems_obs-si_arc_phy_nrt_l4_P1D"
PRODUCT_ID = "SEAICE_ARC_PHY_AUTO_L4_MYNRT_011_024"
MIN_VALID_FRACTION = 0.2  # por defecto; se cambia con --min-valid


def clip_aoi(aoi: dict, max_lat: float, max_lon: float) -> dict:
    """Ventana centrada en el AOI, limitada para que el payload no crezca."""
    clat = (aoi["min_lat"] + aoi["max_lat"]) / 2
    clon = (aoi["min_lon"] + aoi["max_lon"]) / 2
    hl = min(aoi["max_lat"] - aoi["min_lat"], max_lat) / 2
    hn = min(aoi["max_lon"] - aoi["min_lon"], max_lon) / 2
    return {"min_lat": clat - hl, "max_lat": clat + hl, "min_lon": clon - hn, "max_lon": clon + hn}


def fetch_grid(bbox: dict, day: str) -> dict:
    import copernicusmarine

    ds = copernicusmarine.open_dataset(
        dataset_id=DATASET_ID,
        variables=["sic"],
        minimum_longitude=bbox["min_lon"], maximum_longitude=bbox["max_lon"],
        minimum_latitude=bbox["min_lat"], maximum_latitude=bbox["max_lat"],
        start_datetime=f"{day}T00:00:00", end_datetime=f"{day}T23:59:59",
    )
    da = ds["sic"].sortby("latitude").sortby("longitude").isel(time=0).load()
    lat, lon, vals = da.latitude.values, da.longitude.values, da.values
    if len(lat) < 2 or len(lon) < 2:
        raise ValueError("zona demasiado pequeña para la rejilla")
    sic10 = [
        [None if (v != v) else max(0, min(1000, int(round(float(v) * 10)))) for v in row]
        for row in vals
    ]
    return {
        "date": str(da.time.values)[:10],
        "grid": {
            "lat0": round(float(lat[0]), 5), "lon0": round(float(lon[0]), 5),
            "dlat": round(float((lat[-1] - lat[0]) / (len(lat) - 1)), 5),
            "dlon": round(float((lon[-1] - lon[0]) / (len(lon) - 1)), 5),
            "rows": len(lat), "cols": len(lon), "sic10": sic10,
        },
    }


def make_payload(aoi: dict, bbox: dict, data: dict) -> dict:
    sic10 = data["grid"]["sic10"]
    sha = hashlib.sha256(json.dumps(sic10, separators=(",", ":")).encode()).hexdigest()
    return {
        "type": "arctic_ice",
        "version": 1,
        "unit_id": f"ARC-ICE-{aoi['id']}-{data['date']}",
        "tile_id": f"ARCTIC_ICE_{aoi['id'].upper()}_{data['date']}",
        "date": data["date"],
        "region": "arctic",
        "aoi_label": aoi["label"],
        "bbox": {**{k: round(v, 5) for k, v in bbox.items()}, "crs": "EPSG:4326"},
        "source": {
            "name": "copernicus_marine", "product_id": PRODUCT_ID, "dataset_id": DATASET_ID,
            "variable": "sic", "units": "%",
        },
        "grid": data["grid"],
        "grid_sha256": sha,
        "params": {"theme": "arctic_ice_melt", "metric": "ice_area_km2",
                   "method": "copernicus_marine_sic", "ice_threshold_pct": 15},
        "description": f"Área y extensión de hielo marino — {aoi['label']} ({data['date']})",
    }


async def main(args) -> None:
    if not (os.getenv("COPERNICUSMARINE_SERVICE_USERNAME") and os.getenv("COPERNICUSMARINE_SERVICE_PASSWORD")):
        sys.exit("Faltan COPERNICUSMARINE_SERVICE_USERNAME / _PASSWORD en el entorno")

    first = datetime.now(timezone.utc).date() - timedelta(days=3)
    if args.date:
        first = datetime.strptime(args.date, "%Y-%m-%d").date()
    days = [(first - timedelta(days=i)).isoformat() for i in range(args.days)]

    payloads: list[tuple[str, dict]] = []
    for aoi in ARCTIC_AOIS[: args.n]:
        bbox = clip_aoi(aoi, args.max_lat_span, args.max_lon_span)
        for day in days:
            try:
                data = fetch_grid(bbox, day)
            except Exception as e:  # noqa: BLE001
                print(f"  ✗ {aoi['id']} {day}: {type(e).__name__}: {str(e)[:120]}")
                continue
            sic10 = data["grid"]["sic10"]
            total = sum(len(r) for r in sic10)
            valid = sum(1 for r in sic10 for v in r if v is not None)
            if not total or valid / total < args.min_valid:
                print(f"  - {aoi['id']} {day}: casi todo tierra ({valid}/{total}), se omite")
                continue
            p = make_payload(aoi, bbox, data)
            size = len(json.dumps(p, separators=(",", ":"))) // 1024
            print(f"  ✓ {aoi['id']} {data['date']}: {data['grid']['rows']}x{data['grid']['cols']} celdas, {size} KB")
            payloads.append((f"arctic-ice-{aoi['id']}-{data['date']}", p))

    if args.dry_run or not payloads:
        print(f"\n(dry-run) {len(payloads)} tareas preparadas, nada insertado")
        return

    from sqlalchemy import select
    from app.db.database import AsyncSessionLocal
    from app.db.models import Task

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    created = 0
    async with AsyncSessionLocal() as db:
        for name, p in payloads:
            if (await db.execute(select(Task).where(Task.name == name))).scalar_one_or_none():
                print(f"  skip (ya existe): {name}")
                continue
            db.add(Task(name=name, theme="arctic", payload=json.dumps(p, separators=(",", ":")),
                        status="pending", created_at=now))
            created += 1
        await db.commit()
    print(f"\nOK: {created} tareas de hielo marino insertadas")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Seed hielo marino Ártico (Copernicus Marine)")
    ap.add_argument("--n", type=int, default=len(ARCTIC_AOIS), help="Número de zonas")
    ap.add_argument("--date", help="Último día YYYY-MM-DD (por defecto hoy-3)")
    ap.add_argument("--days", type=int, default=1, help="Días consecutivos hacia atrás")
    ap.add_argument("--max-lat-span", type=float, default=0.5)
    ap.add_argument("--max-lon-span", type=float, default=1.0)
    ap.add_argument("--min-valid", type=float, default=MIN_VALID_FRACTION,
                    help="fracción mínima de celdas con dato (resto = tierra); por defecto 0.2")
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main(ap.parse_args()))
