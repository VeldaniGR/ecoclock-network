# client/biodiversity.py
from __future__ import annotations

import time
import zlib
from datetime import datetime, timezone
from typing import Any, Optional

import requests

GBIF_API = "https://api.gbif.org/v1"
GBIF_OCC = f"{GBIF_API}/occurrence/search"
GBIF_MATCH = f"{GBIF_API}/species/match"
TIMEOUT = 30
REAL_METHOD_DEFAULT = "gbif_occurrence_count"
FALLBACK_METHOD = "placeholder_fallback"   # NUNCA debe contarse como medicion real

_taxon_cache: dict[str, int] = {}


def _resolve_taxon_key(name: str) -> int:
    """Resuelve un nombre de taxon a su taxonKey de GBIF. Lanza ValueError si no es fiable."""
    if name in _taxon_cache:
        return _taxon_cache[name]
    r = requests.get(GBIF_MATCH, params={"name": name}, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    key = data.get("usageKey")
    ok = data.get("matchType") in ("EXACT", "FUZZY") and data.get("confidence", 100) >= 90
    if not key or not ok:
        raise ValueError(f"taxon no resuelto de forma fiable en GBIF: {name!r}")
    _taxon_cache[name] = int(key)
    return int(key)


def compute(payload: dict) -> dict[str, Any]:
    """Ejecuta la tarea de biodiversidad contra GBIF.

    Si falla (red, taxon no resuelto...) devuelve un resultado SIMULADO marcado como
    method='placeholder_fallback' y simulated=True, para que no se cuente como real.
    """
    start = time.perf_counter()
    unit_id = payload.get("unit_id", "unknown")
    bbox = payload.get("bbox")
    params = payload.get("params", {})
    source = payload.get("source", {})

    metric = params.get("metric", "species_richness")
    limit = min(int(params.get("limit", 300)), 300)  # maximo de GBIF por pagina
    max_records = int(params.get("max_records", 3000))
    year_from = source.get("year_from", 2015)
    year_to = source.get("year_to", 2024)
    taxon = payload.get("taxon")

    species: set[str] = set()
    fetched = 0
    gbif_total: Optional[int] = None
    simulated = False
    error: Optional[str] = None

    try:
        if not isinstance(bbox, dict):
            raise ValueError("payload sin bbox: no se puede consultar GBIF")
        taxon_key = _resolve_taxon_key(taxon) if taxon else None
        offset = 0
        while fetched < max_records:
            query: dict[str, Any] = {
                "decimalLongitude": f"{bbox['min_lon']},{bbox['max_lon']}",
                "decimalLatitude": f"{bbox['min_lat']},{bbox['max_lat']}",
                "hasCoordinate": "true",
                "hasGeospatialIssue": "false",
                "year": f"{year_from},{year_to}",
                "limit": limit,
                "offset": offset,
            }
            if taxon_key:
                query["taxonKey"] = taxon_key
            if source.get("country"):          # solo si la tarea lo pide expresamente
                query["country"] = source["country"]

            r = requests.get(GBIF_OCC, params=query, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            if gbif_total is None:
                gbif_total = data.get("count")

            results = data.get("results", [])
            if not results:
                break
            for rec in results:
                name = rec.get("species") or rec.get("scientificName")
                if name:
                    species.add(name.strip())
                fetched += 1
            if data.get("endOfRecords") or len(results) < limit:
                break
            offset += limit

        total_occ = int(gbif_total) if gbif_total is not None else fetched
        value = len(species) if metric == "species_richness" else total_occ
        method = params.get("method") or REAL_METHOD_DEFAULT

    except Exception as e:  # noqa: BLE001
        simulated = True
        error = f"{type(e).__name__}: {e}"[:200]
        print(f"[biodiversity] fallback simulado: {error}")
        value = 120 + (zlib.crc32(str(unit_id).encode()) % 400)  # determinista entre ejecuciones
        total_occ = value * 4
        method = FALLBACK_METHOD

    elapsed = time.perf_counter() - start
    out: dict[str, Any] = {
        "type": "biodiversity",
        "version": 1,
        "unit_id": unit_id,
        "taxon": taxon,
        "metric": metric,
        "value": value,
        "unit": "species" if "richness" in metric else "occurrences",
        "occurrence_count": total_occ,
        "species_count": len(species),
        "records_fetched": fetched,
        "truncated": (not simulated) and fetched >= max_records,
        "method": method,
        "simulated": simulated,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "compute_time_sec": round(elapsed, 2),
    }
    if error:
        out["error"] = error
    return out
