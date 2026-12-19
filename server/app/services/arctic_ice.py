# client/arctic_ice.py  (copia identica en server/app/services/arctic_ice.py: el servidor
# la usa como REFERENCIA para recalcular cada resultado; no editar solo una de las dos)
"""Hielo marino del Ártico: cálculo sobre la rejilla que viaja en el payload.

Datos: Copernicus Marine, SEAICE_ARC_PHY_AUTO_L4_MYNRT_011_024 (concentración de hielo
'sic', %, rejilla diaria). El servidor recorta la zona y la incluye en el payload
(grid.sic10 = décimas de %, null = sin dato) junto con su hash SHA-256. El cliente
comprueba el hash y calcula el área y la extensión del hielo. Mismo código en Dart.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone
from typing import Any

KM_PER_DEG = 111.195          # 2·π·6371 km / 360
METHOD = "copernicus_marine_sic"


def grid_hash(sic10: list) -> str:
    return hashlib.sha256(json.dumps(sic10, separators=(",", ":")).encode()).hexdigest()


def compute(payload: dict) -> dict[str, Any]:
    t0 = time.perf_counter()
    grid = payload.get("grid") or {}
    sic10 = grid.get("sic10")
    if not isinstance(sic10, list) or not sic10:
        raise ValueError("payload sin rejilla (grid.sic10)")

    h = grid_hash(sic10)
    if h != payload.get("grid_sha256"):
        raise ValueError("la rejilla no coincide con su hash: no se calcula")

    lat0, dlat, dlon = float(grid["lat0"]), float(grid["dlat"]), float(grid["dlon"])
    thr10 = float((payload.get("params") or {}).get("ice_threshold_pct", 15)) * 10.0

    area = extent = valid_area = 0.0
    valid = total = 0
    for i, row in enumerate(sic10):
        lat = lat0 + i * dlat
        cell = (dlat * KM_PER_DEG) * (dlon * KM_PER_DEG * math.cos(math.radians(lat)))
        for v in row:
            total += 1
            if v is None:
                continue
            valid += 1
            valid_area += cell
            area += (v / 1000.0) * cell
            if v >= thr10:
                extent += cell

    src = payload.get("source") or {}
    return {
        "type": "arctic_ice",
        "version": 1,
        "unit_id": payload.get("unit_id", "unknown"),
        "metric": "ice_area_km2",
        "value": round(area, 3),
        "unit": "km2",
        "ice_area_km2": round(area, 3),
        "ice_extent_km2": round(extent, 3),
        "mean_sic_pct": round(area / valid_area * 100.0, 2) if valid_area else None,
        "valid_cells": valid,
        "total_cells": total,
        "valid_fraction": round(valid / total, 4) if total else 0.0,
        "date": payload.get("date"),
        "dataset_id": src.get("dataset_id"),
        "grid_sha256": h,
        "method": METHOD,
        "simulated": False,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "compute_time_sec": round(time.perf_counter() - t0, 3),
    }
