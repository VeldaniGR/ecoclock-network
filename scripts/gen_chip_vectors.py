#!/usr/bin/env python3
"""Genera vectores de prueba para el port Dart de client/chip_ndvi.py.

Cada caso lleva un payload completo (chip, input_hash, radiometry, chip_data en
zlib+base64) y el resultado esperado calculado con el cliente Python. Los casos de error
llevan "expect_error": true. Salida: JSON para `flutter test`.

Uso (desde la raiz del repo, con client/chiphash.py y client/chip_ndvi.py importables):
  python scripts/gen_chip_vectors.py --out app/test/fixtures/chip_ndvi_vectors.json
"""
from __future__ import annotations

import argparse
import base64
import copy
import json
import sys
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent, HERE.parent / "client"):
    sys.path.insert(0, str(p))
try:
    from client import chip_ndvi, chiphash
except ImportError:
    import chip_ndvi
    import chiphash

C = chiphash.CHIP
SCENE = "S2B_MSIL2A_20260526T104629_N0512_R008_T31TDG_20260526T140000"
RNG = np.random.default_rng(20260526)


def smooth(lo, hi, noise=4):
    """Mosaico de bloques + ruido pequeño (comprime razonablemente; no es ruido blanco)."""
    y, x = np.mgrid[0:C, 0:C]
    base = lo + (hi - lo) * (((x // 16) * 7 + (y // 16) * 13) % 17) / 16.0  # bloques
    return np.clip(base + RNG.integers(-noise, noise + 1, (C, C)), 1, 65535).astype(np.uint16)


def encode(arrays):
    raw = b"".join(np.ascontiguousarray(a, dtype="<u2").tobytes() for a in arrays)
    return {"encoding": "zlib+base64", "raw_bytes": len(raw),
            "data": base64.b64encode(zlib.compress(raw, 9)).decode("ascii")}


def payload(arrays, bands, row=7, col=11, scene=SCENE, radiometry=None):
    return {
        "type": "ndvi", "version": 2, "unit_id": f"NDV-31TDG-20260526-R{row:02d}C{col:02d}",
        "chip": {"format": chiphash.FORMAT, "scene_ref": scene, "row": row, "col": col,
                 "size": C, "bands": bands},
        "input_hash": chiphash.chip_hash(scene, row, col, bands, arrays),
        "radiometry": radiometry or {"dtype": "uint16", "nodata_dn": 0,
                                     "scale": 0.0001, "offset": -0.1},
        "chip_data": encode(arrays),
    }


def ok_case(name, desc, pl):
    out = chip_ndvi.compute(copy.deepcopy(pl))
    return {"name": name, "description": desc, "payload": pl,
            "expected": {k: out[k] for k in ("ndvi", "n_valid", "n_total", "input_hash",
                                             "method", "version", "type")}}


def err_case(name, desc, pl):
    try:
        chip_ndvi.compute(copy.deepcopy(pl))
    except Exception as e:  # noqa: BLE001
        return {"name": name, "description": desc, "payload": pl, "expect_error": True,
                "python_error": f"{type(e).__name__}: {e}"}
    raise SystemExit(f"el caso de error {name!r} no falla en Python")


def build():
    cases = []
    b2 = ["B04", "B08"]
    b4 = ["B02", "B03", "B04", "B08"]

    # 1. vegetación típica, sin ceros, 2 bandas
    red, nir = smooth(500, 1800), smooth(2500, 5000)
    cases.append(ok_case("vegetation_2bands", "sin nodata, bandas B04,B08",
                         payload([red, nir], b2)))

    # 2. 4 bandas como las del seed (B04/B08 no son las primeras)
    blue, green = smooth(300, 900), smooth(500, 1200)
    cases.append(ok_case("vegetation_4bands_seed_order", "B02,B03,B04,B08 como seed_chip_tasks",
                         payload([blue, green, red, nir], b4, row=0, col=41)))

    # 3. ~0,8 % de ceros sueltos en cada banda (elegible) + ceros solapados
    r, n = red.copy(), nir.copy()
    idx = RNG.choice(C * C, 520, replace=False)
    r.ravel()[idx[:300]] = 0
    n.ravel()[idx[200:]] = 0
    cases.append(ok_case("sparse_nodata", "ceros sueltos en rojo y NIR (algunos coinciden)",
                         payload([r, n], b2, row=41, col=0)))

    # 4. recorte a [-1, 1] y denominador <= 0
    r = smooth(1200, 1300, 5); n = smooth(2000, 2100, 5)
    r[:8, :], n[:8, :] = 1, 3000        # NDVI > 1 antes de recortar -> 1
    r[8:16, :], n[8:16, :] = 3000, 1    # NDVI < -1 antes de recortar -> -1
    r[16:24, :], n[16:24, :] = 400, 400  # den = 800-2000 <= 0 -> inválido
    r[24:32, :], n[24:32, :] = 1000, 1000  # den = 0 -> inválido
    r[32:40, :], n[32:40, :] = 1001, 1000  # den = 1 -> válido
    cases.append(ok_case("clip_and_denominator", "recorte y denominador <= 0",
                         payload([r, n], b2, row=3, col=3)))

    # 5. agua: NDVI negativo
    cases.append(ok_case("water_negative", "NDVI medio negativo",
                         payload([smooth(2500, 3500), smooth(1500, 2500)], b2, row=20, col=20)))

    # 6. un único píxel válido
    r = np.zeros((C, C), np.uint16); n = np.zeros((C, C), np.uint16)
    r[100, 100], n[100, 100] = 1500, 3000
    cases.append(ok_case("single_valid_pixel", "n_valid = 1",
                         payload([r, n], b2, row=5, col=5)))

    # 7. offset distinto (-0,05 con escala 1e-4 -> -500) y valores altos (uint16 grande)
    cases.append(ok_case("other_offset", "offset -0.05 => offset_dn -500; DN altos",
                         payload([smooth(20000, 30000), smooth(40000, 65000)], b2,
                                 radiometry={"dtype": "uint16", "nodata_dn": 0,
                                             "scale": 0.0001, "offset": -0.05})))

    # ------------------------------ casos de error
    good = payload([red, nir], b2)
    p = copy.deepcopy(good); p["input_hash"] = "0" * 64
    cases.append(err_case("bad_input_hash", "hash distinto del de los píxeles", p))

    p = copy.deepcopy(good)
    raw = bytearray(zlib.decompress(base64.b64decode(p["chip_data"]["data"])))
    raw[1000] ^= 1  # un bit cambiado, hash del payload intacto
    p["chip_data"]["data"] = base64.b64encode(zlib.compress(bytes(raw))).decode()
    cases.append(err_case("tampered_pixel", "un bit alterado en chip_data", p))

    p = copy.deepcopy(good); p["chip_data"]["raw_bytes"] -= 2
    cases.append(err_case("raw_bytes_mismatch", "raw_bytes no cuadra con las bandas", p))

    p = copy.deepcopy(good); p["chip_data"]["encoding"] = "gzip+base64"
    cases.append(err_case("bad_encoding", "encoding no soportado", p))

    p = copy.deepcopy(good); del p["chip_data"]
    cases.append(err_case("no_chip_data", "la APK no lee COG: debe fallar", p))

    p = copy.deepcopy(good); p["chip"]["format"] = "ecoclock-chip/2"
    cases.append(err_case("bad_format", "formato de chip desconocido", p))

    p = payload([red, red], ["B04", "B03"])
    cases.append(err_case("missing_b08", "el chip no incluye B08", p))

    zeros = np.zeros((C, C), np.uint16)
    cases.append(err_case("no_valid_pixels", "todo nodata", payload([zeros, zeros], b2)))

    p = copy.deepcopy(good)
    z = base64.b64decode(p["chip_data"]["data"])
    p["chip_data"]["data"] = base64.b64encode(z[: len(z) // 2]).decode()
    cases.append(err_case("truncated_zlib", "zlib truncado", p))

    # bomba: raw_bytes correcto pero el flujo descomprime a mucho más
    p = copy.deepcopy(good)
    bomb = zlib.compress(b"\0" * (50 * 1024 * 1024), 9)
    p["chip_data"]["data"] = base64.b64encode(bomb).decode()
    cases.append(err_case("zlib_bomb", "descomprime a 50 MB: debe abortar al pasarse", p))

    p = copy.deepcopy(good); p["chip"]["scene_ref"] = "S2B;evil"
    cases.append(err_case("bad_scene_token", "scene_ref con ';'", p))
    p = copy.deepcopy(good); p["chip"]["row"] = 42
    cases.append(err_case("out_of_bounds", "chip fuera de la tesela", p))
    return cases


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="chip_ndvi_vectors.json")
    a = ap.parse_args()
    cases = build()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"version": 1, "cases": cases}, separators=(",", ":")))
    kb = Path(a.out).stat().st_size // 1024
    for c in cases:
        e = c.get("expected")
        print(f"{c['name']:30} " + (f"ndvi={e['ndvi']} n_valid={e['n_valid']}" if e
                                     else f"ERROR ({c['python_error'][:60]})"))
    print(f"\n{len(cases)} casos, {kb} KB -> {a.out}")
