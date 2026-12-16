# client/chip_ndvi.py
"""NDVI sobre un chip Sentinel-2 (ecoclock-chip/1): cálculo en el cliente.

El payload (version 2) lleva el chip (scene_ref, row, col, bands), el `input_hash`
esperado, la radiometría y los píxeles ya recortados por el servidor (`chip_data`:
bytes del hash, uint16 LE por banda en orden, comprimidos con zlib y en base64). Si no
hay `chip_data`, lee los COG de `sources.cog`. En ambos casos comprueba que el hash de
lo leído coincide con `input_hash` (si no, no calcula) y devuelve el NDVI medio.

Método ecoclock-ndvi-chip/1 (el mismo código debe existir en Dart):
  - DN crudos uint16 de B04 (rojo) y B08 (NIR); el offset de reflectancia se aplica en
    enteros: offset_dn = round(offset / scale) (-1000 con baseline >= 04.00), de modo que
        NDVI = (N - R) / (N + R + 2 * offset_dn)
    (la escala se cancela; no hay coma flotante hasta la división final).
  - píxel válido: N != 0 y R != 0 (nodata) y el denominador > 0.
  - NDVI de cada píxel recortado a [-1, 1]; resultado = media (float64) de los válidos.
"""
from __future__ import annotations

import base64
import time
import zlib
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

try:
    from client import chiphash
except ImportError:  # ejecución suelta, con chiphash.py al lado
    import chiphash

METHOD = "ecoclock-ndvi-chip/1"


def inline_arrays(chip_data: dict, bands: list) -> list:
    """Decodifica `chip_data` (zlib+base64) en una lista de arrays uint16 256x256."""
    if chip_data.get("encoding") != "zlib+base64":
        raise ValueError(f"encoding de chip_data no soportado: {chip_data.get('encoding')!r}")
    expected = len(bands) * chiphash.CHIP * chiphash.CHIP * 2
    if chip_data.get("raw_bytes") != expected:
        raise ValueError("chip_data con tamaño inesperado")
    # límite de salida: evita descompresiones desmesuradas
    raw = zlib.decompressobj().decompress(base64.b64decode(chip_data["data"]), expected + 1)
    if len(raw) != expected:
        raise ValueError("chip_data corrupto (tamaño tras descomprimir)")
    a = np.frombuffer(raw, dtype="<u2").reshape(len(bands), chiphash.CHIP, chiphash.CHIP)
    return [a[i].astype(np.uint16) for i in range(len(bands))]


def compute(payload: dict, read: Callable | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    chip = payload.get("chip") or {}
    if chip.get("format") != chiphash.FORMAT:
        raise ValueError(f"formato de chip no soportado: {chip.get('format')!r}")
    bands = list(chip["bands"])
    if "B04" not in bands or "B08" not in bands:
        raise ValueError("el chip no incluye B04 y B08")
    sources = (payload.get("sources") or {}).get("cog") or {}
    row, col, scene = chip["row"], chip["col"], chip["scene_ref"]

    if read is not None:
        arrays = read(sources, bands, row, col)
    elif payload.get("chip_data"):
        arrays = inline_arrays(payload["chip_data"], bands)
    else:
        arrays = chiphash.read_chip(sources, bands, row, col)
    h = chiphash.chip_hash(scene, row, col, bands, arrays)
    if h != payload.get("input_hash"):
        raise ValueError("los píxeles leídos no coinciden con input_hash: no se calcula")

    rad = payload.get("radiometry") or {}
    scale = float(rad.get("scale", 0.0001))
    off_dn = (int(rad["offset_dn"]) if rad.get("offset_dn") is not None
              else int(round(float(rad.get("offset", -0.1)) / scale)))

    by = dict(zip(bands, arrays))
    red_dn, nir_dn = by["B04"], by["B08"]
    red = red_dn.astype(np.int64)
    nir = nir_dn.astype(np.int64)
    den = nir + red + 2 * off_dn
    valid = (red_dn != 0) & (nir_dn != 0) & (den > 0)
    n_valid = int(valid.sum())
    if n_valid == 0:
        raise ValueError("el chip no tiene píxeles válidos")
    px = np.clip((nir[valid] - red[valid]) / den[valid], -1.0, 1.0)
    ndvi = float(px.mean(dtype=np.float64))

    return {
        "type": "ndvi",
        "version": 2,
        "unit_id": payload.get("unit_id", "unknown"),
        "ndvi": round(ndvi, 4),
        "n_valid": n_valid,
        "n_total": int(red_dn.size),
        "input_hash": h,
        "method": METHOD,
        "simulated": False,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "compute_time_sec": round(time.perf_counter() - t0, 3),
    }
