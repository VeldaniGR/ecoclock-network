# client/chip_posidonia.py
"""Superficie de Posidonia sobre un chip Sentinel-2 (ecoclock-chip/1): cálculo en el cliente.

Mismo esquema que chip_ndvi.py: el payload (version 2) lleva el chip, el `input_hash`
esperado, la radiometría y los píxeles (`chip_data`). Se comprueba el hash antes de calcular.

Dos métodos; el payload decide cuál se usa (el cliente no elige):

  ecoclock-posidonia-bands/1   (OPCIÓN A, sin máscara)
      Solo umbrales sobre bandas. Se usa cuando el payload NO trae "mask".
  ecoclock-posidonia-mask/1    (OPCIÓN B, con máscara)
      Cartografía rasterizada (payload["mask"], formato ecoclock-mask/1). Se usa cuando el
      payload trae "mask". Se comprueba mask_hash antes de calcular.

Todo en ENTEROS (sin coma flotante), para que Python y Dart den el mismo resultado exacto.
Con el offset radiométrico ya aplicado (offset_dn, -1000 con baseline >= 04.00):
    B = B02 + off, G = B03 + off, N = B08 + off          (unidades de reflectancia * 1e4)
  píxel válido : B02 != 0 y B03 != 0 y B08 != 0 (nodata a 0)
  agua         : N <= nir_max
  bands/1      : válido y agua y green_min <= G <= green_max y G*1000 >= gb_ratio_min_permille * B
  mask/1       : válido y agua y mask == 1
  superficie   : n_posidonia * pixel_area_m2

Los umbrales viajan en payload["params"]["thresholds"] (los fija el servidor al sembrar);
el cliente no tiene valores por defecto, así no pueden divergir Python y Dart.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

try:
    from client import chiphash, chipmask
    from client.chip_ndvi import inline_arrays
except ImportError:  # ejecución suelta, con los ficheros al lado
    import chiphash
    import chipmask
    from chip_ndvi import inline_arrays

METHOD_BANDS = "ecoclock-posidonia-bands/1"
METHOD_MASK = "ecoclock-posidonia-mask/1"
THRESHOLD_KEYS = ("nir_max", "green_min", "green_max", "gb_ratio_min_permille")
NEEDED = ("B02", "B03", "B08")


def classify(by: dict, off_dn: int, thr: dict, mask=None):
    """(valid, posidonia) como arrays bool. `by` = {banda: uint16 256x256}."""
    valid = np.ones((chiphash.CHIP, chiphash.CHIP), dtype=bool)
    for b in NEEDED:
        valid &= by[b] != 0
    blue = by["B02"].astype(np.int64) + off_dn
    green = by["B03"].astype(np.int64) + off_dn
    nir = by["B08"].astype(np.int64) + off_dn
    water = nir <= int(thr["nir_max"])
    if mask is None:
        posi = (valid & water
                & (green >= int(thr["green_min"])) & (green <= int(thr["green_max"]))
                & (green * 1000 >= int(thr["gb_ratio_min_permille"]) * blue))
    else:
        posi = valid & water & np.asarray(mask, dtype=bool)
    return valid, posi


def compute(payload: dict, read: Callable | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    chip = payload.get("chip") or {}
    if chip.get("format") != chiphash.FORMAT:
        raise ValueError(f"formato de chip no soportado: {chip.get('format')!r}")
    bands = list(chip["bands"])
    for b in NEEDED:
        if b not in bands:
            raise ValueError(f"el chip no incluye {b}")
    params = payload.get("params") or {}
    thr = params.get("thresholds") or {}
    if any(k not in thr for k in THRESHOLD_KEYS):
        raise ValueError("faltan umbrales en params.thresholds")
    pixel_area = int(params.get("pixel_area_m2", 100))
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

    # --- máscara (opción B). Para volver a la opción A basta con que la tarea no la traiga.
    mask, m_hash = None, None
    if payload.get("mask"):
        mask = chipmask.decode_mask(payload["mask"])
        m_hash = chipmask.mask_hash(h, mask)
        if m_hash != payload["mask"].get("hash"):
            raise ValueError("la máscara no coincide con mask.hash: no se calcula")
    elif params.get("mask_required"):
        raise ValueError("la tarea exige máscara y no la trae")
    method = METHOD_MASK if mask is not None else METHOD_BANDS
    if params.get("method") not in (None, method):
        raise ValueError(f"método de la tarea ({params.get('method')}) distinto del que toca ({method})")

    rad = payload.get("radiometry") or {}
    scale = float(rad.get("scale", 0.0001))
    off_dn = (int(rad["offset_dn"]) if rad.get("offset_dn") is not None
              else int(round(float(rad.get("offset", -0.1)) / scale)))

    valid, posi = classify(dict(zip(bands, arrays)), off_dn, thr, mask)
    n_valid = int(valid.sum())
    if n_valid == 0:
        raise ValueError("el chip no tiene píxeles válidos")
    n_posi = int(posi.sum())

    out = {
        "type": "posidonia",
        "version": 2,
        "unit_id": payload.get("unit_id", "unknown"),
        "value": float(n_posi * pixel_area),
        "metric": "surface_m2",
        "n_posidonia": n_posi,
        "n_valid": n_valid,
        "n_total": int(valid.size),
        "pixel_area_m2": pixel_area,
        "input_hash": h,
        "method": method,
        "simulated": False,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "compute_time_sec": round(time.perf_counter() - t0, 3),
    }
    if m_hash is not None:
        out["mask_hash"] = m_hash
    return out
