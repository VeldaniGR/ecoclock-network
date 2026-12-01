"""
Asignación de hexágonos del mapa de impacto a partir de coordenadas.

Diseño v1:
- Loseta Ártico (proyección simple por lat/lon)
- Loseta Fungi (Europa – hongos)

Más adelante se puede sustituir por una proyección real sin cambiar la interfaz pública.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# Configuración de las losetas
# ---------------------------------------------------------------------------

ARCTIC_BBOX = {
    "min_lon": -180.0,
    "max_lon":  180.0,
    "min_lat":   60.0,
    "max_lat":   90.0,
}

# Bounding box amplio de Europa para hongos (cubre todas las AOIs que usamos)
FUNGI_BBOX = {
    "min_lon": -11.0,   # Atlántico
    "max_lon":  32.0,   # Este de Europa
    "min_lat":  35.0,   # Norte de África / sur Mediterráneo
    "max_lat":  72.0,   # Norte de Escandinavia
}

# Rejilla común (debe coincidir con el diseño de la loseta PDF)
GRID_COLS = 10
GRID_ROWS = 10
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def point_in_bbox(lat: float, lon: float, bbox: dict) -> bool:
    return (
        bbox["min_lat"] <= lat <= bbox["max_lat"]
        and bbox["min_lon"] <= lon <= bbox["max_lon"]
    )


def latlon_to_hex(lat: float, lon: float, bbox: dict) -> Optional[str]:
    """Convierte (lat, lon) en código de hexágono dentro del bbox dado."""
    if not point_in_bbox(lat, lon, bbox):
        return None

    # Normalizar a [0, 1]
    x = (lon - bbox["min_lon"]) / (bbox["max_lon"] - bbox["min_lon"])  # 0 = oeste
    y = (bbox["max_lat"] - lat) / (bbox["max_lat"] - bbox["min_lat"])  # 0 = norte

    x = _clamp(x, 0.0, 0.9999)
    y = _clamp(y, 0.0, 0.9999)

    col = int(x * GRID_COLS) + 1
    row = int(y * GRID_ROWS)

    if row >= len(LETTERS):
        row = len(LETTERS) - 1

    return f"{LETTERS[row]}{col}"


def bbox_centroid(bbox: dict) -> Optional[Tuple[float, float]]:
    """Extrae el centroide de un bbox de tarea."""
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        min_lon, min_lat, max_lon, max_lat = bbox
    elif isinstance(bbox, dict):
        try:
            min_lon = float(bbox["min_lon"])
            min_lat = float(bbox["min_lat"])
            max_lon = float(bbox["max_lon"])
            max_lat = float(bbox["max_lat"])
        except (KeyError, TypeError, ValueError):
            return None
    else:
        return None

    lat = (min_lat + max_lat) / 2.0
    lon = (min_lon + max_lon) / 2.0
    return lat, lon


def payload_to_hex(payload: dict, tile_slug: str = "arctic") -> Optional[str]:
    """
    Dado el payload JSON de una tarea, devuelve el hex_code de la loseta
    si el centroide cae dentro.
    """
    if tile_slug == "arctic":
        target_bbox = ARCTIC_BBOX
    elif tile_slug == "fungi":
        target_bbox = FUNGI_BBOX
    else:
        return None

    bbox = payload.get("bbox")
    if not bbox:
        aoi = payload.get("aoi") or payload.get("geometry") or {}
        bbox = aoi.get("bbox") if isinstance(aoi, dict) else None

    if not bbox:
        return None

    centroid = bbox_centroid(bbox)
    if not centroid:
        return None

    lat, lon = centroid
    return latlon_to_hex(lat, lon, target_bbox)
