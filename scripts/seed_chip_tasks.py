#!/usr/bin/env python3
"""Seed de tareas NDVI / Posidonia por chips (ecoclock-chip/1) -> tabla tasks.

Busca escenas Sentinel-2 L2A en Earth Search (COG publicos), elige chips de 256x256
dentro de un bbox, comprueba la elegibilidad (ceros; y, si hay SCL, nubes y tierra/mar),
calcula el hash de entrada y crea una Task por chip (payload version 2).

Requisitos: rasterio, numpy y chiphash.py (en app/services/ o junto a este script).
No necesita credenciales: solo lee COG publicos.

Uso (desde la raiz del repo, como los otros seeds):
  python scripts/seed_chip_tasks.py --type ndvi --bbox -0.5 38.5 0.5 39.5 --n 5 --dry-run
  python scripts/seed_chip_tasks.py --type posidonia --bbox 2.3 39.3 3.5 40.1 --n 5 \
         --method <nombre-del-metodo> --theme <tema-de-la-campana>
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import random
import re
import sys
import urllib.error
import zlib
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.warp import transform_bounds
from rasterio.windows import Window, bounds as window_bounds

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "client"))  # para --probe (chip_posidonia.py)
try:
    from app.services import chiphash, chipmask
except ImportError:  # ejecucion suelta, con chiphash.py y chipmask.py al lado
    import chiphash
    import chipmask

E84_SEARCH = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-c1-l2a"
BANDS = ["B02", "B03", "B04", "B08"]
E84_ASSET = {"B02": "blue", "B03": "green", "B04": "red", "B08": "nir"}

# Los COG declaran scale/offset, pero el JP2 no: se fija aqui para que el cliente
# no dependa de los metadatos del fichero. Baseline >= 04.00 (N0513 lo es).
RADIOMETRY = {"dtype": "uint16", "nodata_dn": 0, "scale": 0.0001, "offset": -0.1,
              "offset_dn": -1000}  # entero ya calculado: Python y Dart no redondean

# Clases SCL (20 m): 3 sombra de nube, 8/9 nube media/alta, 10 cirro; 4 vegetacion,
# 5 suelo desnudo, 6 agua.
# Tema por defecto de cada tipo (debe coincidir con Task.theme de la campaña).
THEME_DEFAULT = {"ndvi": "forest"}

# Posidonia. Umbrales ENTEROS (reflectancia * 1e4, con offset ya aplicado) de la opcion A
# (solo bandas). SIN CALIBRAR: son un punto de partida; se ajustan contra la mascara real
# cuando haya licencia. Viajan en el payload (params.thresholds): el cliente no los inventa.
POSIDONIA_THRESHOLDS = {"nir_max": 300, "green_min": 150, "green_max": 450,
                        "gb_ratio_min_permille": 900}
POSIDONIA_METHOD_BANDS = "ecoclock-posidonia-bands/1"   # opcion A (sin mascara)
POSIDONIA_METHOD_MASK = "ecoclock-posidonia-mask/1"     # opcion B (con mascara)

SCL_CLOUD = (3, 8, 9, 10)
THEME_CLASSES = {"ndvi": (4, 5), "posidonia": (6,)}
THEME_MIN = {"ndvi": 0.5, "posidonia": 0.8}
SCL_CHIP = chiphash.CHIP // 2  # el SCL es de 20 m: 128x128 por chip
SCL_NAMES = {0: "sin dato", 1: "saturado", 2: "zona oscura", 3: "sombra de nube",
             4: "vegetacion", 5: "suelo desnudo", 6: "agua", 7: "sin clasificar",
             8: "nube media", 9: "nube alta", 10: "cirro", 11: "nieve"}


# ------------------------------------------------------------------ geometria
def chips_in_bbox(transform, crs, shape, bbox):
    """(row, col) de los chips completos de la tesela que tocan el bbox WGS84."""
    if tuple(shape) != (chiphash.TILE, chiphash.TILE):
        return []
    xmin, ymin, xmax, ymax = transform_bounds("EPSG:4326", crs, *bbox, densify_pts=21)
    step = chiphash.CHIP
    sx, sy = transform.a * step, -transform.e * step
    c_lo = max(0, math.floor((xmin - transform.c) / sx))
    c_hi = min(chiphash.MAX_INDEX, math.floor((xmax - transform.c) / sx))
    r_lo = max(0, math.floor((transform.f - ymax) / sy))
    r_hi = min(chiphash.MAX_INDEX, math.floor((transform.f - ymin) / sy))
    return [(r, c) for r in range(r_lo, r_hi + 1) for c in range(c_lo, c_hi + 1)]


def chip_bbox_4326(transform, crs, row, col):
    r0, c0, h, w = chiphash.window(row, col)
    b = window_bounds(Window(c0, r0, w, h), transform)
    west, south, east, north = transform_bounds(crs, "EPSG:4326", *b, densify_pts=21)
    return {"min_lon": round(west, 6), "min_lat": round(south, 6),
            "max_lon": round(east, 6), "max_lat": round(north, 6), "crs": "EPSG:4326"}


def tile_geometry(href):
    with rasterio.open(href) as ds:
        return (ds.height, ds.width), ds.transform, ds.crs


def scl_fractions(href, row, col, theme_classes):
    """(fraccion de nube/sombra, fraccion de la clase del tema, clase dominante) o None."""
    with rasterio.open(href) as ds:
        if (ds.height, ds.width) != (chiphash.TILE // 2, chiphash.TILE // 2):
            return None
        a = ds.read(1, window=Window(col * SCL_CHIP, row * SCL_CHIP, SCL_CHIP, SCL_CHIP))
    classes, counts = np.unique(a, return_counts=True)
    return (float(np.isin(a, SCL_CLOUD).mean()), float(np.isin(a, theme_classes).mean()),
            int(classes[counts.argmax()]))


# ------------------------------------------------------------------- catalogo
def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def norm_dates(s):
    return "/".join(p if "T" in p else p + ("T00:00:00Z" if i == 0 else "T23:59:59Z")
                    for i, p in enumerate(s.split("/")))


def search_scenes(bbox, dates, max_cloud, limit):
    """Escenas distintas (por producto), de menos a mas nubes."""
    base = {"collections": [COLLECTION], "bbox": bbox,
            "datetime": norm_dates(dates), "limit": 100}
    try:
        feats = _post(E84_SEARCH, dict(
            base, query={"eo:cloud_cover": {"lt": max_cloud}},
            sortby=[{"field": "properties.eo:cloud_cover", "direction": "asc"}],
        )).get("features", [])
    except urllib.error.HTTPError:  # mismo respaldo que chip_probe.py
        feats = _post(E84_SEARCH, base).get("features", [])
        feats = [f for f in feats if f["properties"].get("eo:cloud_cover", 100) < max_cloud]
        feats.sort(key=lambda f: f["properties"].get("eo:cloud_cover", 100))
    seen, out = set(), []
    for f in feats:
        uri = f["properties"].get("s2:product_uri")
        if uri and uri not in seen:
            seen.add(uri)
            out.append(f)
    return out[:limit]


# ---------------------------------------------------------------- seleccion
def pick_chips(feat, kind, bbox, n, rng, *, use_scl=True, max_cloud=0.02,
               min_theme=None, max_tries=60, bail=20, mask_fn=None, min_mask=0.0):
    """Hasta n chips elegibles de una escena, con su hash de entrada."""
    scene_ref = feat["properties"]["s2:product_uri"].replace(".SAFE", "")
    hrefs = {b: feat["assets"][E84_ASSET[b]]["href"] for b in BANDS}
    shape, transform, crs = tile_geometry(hrefs["B04"])
    cands = chips_in_bbox(transform, crs, shape, bbox)
    rng.shuffle(cands)
    scl_href = (feat["assets"].get("scl") or {}).get("href") if use_scl else None
    min_theme = THEME_MIN[kind] if min_theme is None else min_theme

    picked, tried, scl_rejects = [], 0, 0
    for row, col in cands:
        if len(picked) >= n or tried >= max_tries:
            break
        tried += 1
        quality = {}
        if scl_href:
            fr = scl_fractions(scl_href, row, col, THEME_CLASSES[kind])
            if fr is not None:
                cloud, theme, dom = fr
                if cloud > max_cloud or theme < min_theme:
                    scl_rejects += 1
                    print(f"    - {row}:{col} descartado por SCL (nube {cloud:.2f}, "
                          f"{kind} {theme:.2f}, domina {dom}={SCL_NAMES.get(dom, '?')})")
                    if scl_rejects >= bail and not picked:
                        print(f"    ! {bail} chips seguidos sin {kind}: se pasa a la "
                              f"siguiente escena (revisa el bbox)")
                        break
                    continue
                quality.update(scl_cloud=round(cloud, 4), scl_theme=round(theme, 4))
        arrays = chiphash.read_chip(hrefs, BANDS, row, col)
        if not chiphash.is_eligible(arrays):
            print(f"    - {row}:{col} no elegible (ceros)")
            continue
        quality["max_zero_pct"] = round(100 * max(float((a == 0).mean()) for a in arrays), 4)
        # Opcion B: la mascara es el criterio principal (sustituye al "agua" de SCL).
        mask = None
        if mask_fn is not None:
            mask = mask_fn(row, col, transform, crs)
            frac = float(mask.mean())
            if frac < min_mask:
                print(f"    - {row}:{col} descartado por mascara ({frac:.3f} < {min_mask})")
                continue
            quality["mask_frac"] = round(frac, 4)
        h = chiphash.chip_hash(scene_ref, row, col, BANDS, arrays)
        picked.append({
            "row": row, "col": col, "scene_ref": scene_ref, "hrefs": hrefs,
            "hash": h,
            "bbox": chip_bbox_4326(transform, crs, row, col), "quality": quality,
            "arrays": arrays,
            "mask": mask,
            "mask_hash": chipmask.mask_hash(h, mask) if mask is not None else None,
        })
        print(f"    + {row}:{col} ok ({quality})")
    return picked


# ------------------------------------------------------------------- payload
def encode_chip_data(arrays):
    """Bytes exactos del hash (bandas en orden, uint16 LE, C-contiguo) -> zlib+base64."""
    raw = b"".join(np.ascontiguousarray(a, dtype="<u2").tobytes() for a in arrays)
    return {"encoding": "zlib+base64", "raw_bytes": len(raw),
            "data": base64.b64encode(zlib.compress(raw, 9)).decode("ascii")}


def tile_and_day(scene_ref):
    tile = re.search(r"_T(\d{2}[A-Z]{3})_", scene_ref).group(1)
    return tile, scene_ref.split("_")[2][:8]


def build_payload(kind, feat, c, method, region, inline=True, mask_source=None):
    p = feat["properties"]
    tile, day = tile_and_day(c["scene_ref"])
    unit_id = f"{kind[:3].upper()}-{tile}-{day}-R{c['row']:02d}C{c['col']:02d}"
    if kind == "ndvi":
        params = {"method": method, "formula": "(B08-B04)/(B08+B04)",
                  "valid_rule": "B04!=0 and B08!=0 and denominator>0 (offset applied)",
                  "pixel_clip": [-1.0, 1.0]}
    else:
        params = {"metric": "surface_m2", "method": method, "pixel_area_m2": 100,
                  "thresholds": dict(POSIDONIA_THRESHOLDS),
                  "valid_rule": "B02!=0 and B03!=0 and B08!=0"}
    payload = {
        "type": kind, "version": 2, "unit_id": unit_id, "tile_id": f"{tile}_{day}",
        "region": region, "datetime": p.get("datetime"), "cloud_cover": p.get("eo:cloud_cover"),
        "bbox": c["bbox"],
        "source": {"name": "earth_search_cog", "collection": COLLECTION, "stac_id": feat["id"]},
        "chip": {"format": chiphash.FORMAT, "scene_ref": c["scene_ref"], "row": c["row"],
                 "col": c["col"], "size": chiphash.CHIP, "bands": BANDS},
        "sources": {"cog": c["hrefs"]},
        "input_hash": c["hash"],
        "radiometry": RADIOMETRY,
        "quality": c["quality"],
        "params": params,
        "description": f"{kind.upper()} sobre chip {c['row']}:{c['col']} de {tile} ({day})",
    }
    if c.get("mask") is not None:  # opcion B; sin esto, la tarea es de opcion A (bandas)
        payload["mask"] = dict(chipmask.encode_mask(c["mask"]),
                               hash=c["mask_hash"], source=mask_source)
        payload["params"]["mask_required"] = True
    if inline:  # el servidor entrega los píxeles; "sources" queda como origen/auditoría
        payload["chip_data"] = encode_chip_data(c["arrays"])
    return payload


def task_name(kind, c):
    tile, day = tile_and_day(c["scene_ref"])
    return f"{kind}-chip-{tile}-{day}-r{c['row']}c{c['col']}"


# ---------------------------------------------------------------------- main
def make_mask_fn(args):
    """Proveedor de mascara por chip, o None (opcion A, solo bandas).

    PUNTO DE ENGANCHE de la mascara real: cuando haya licencia, aqui se anade
    `--mask file` y se devuelve una funcion (row, col, transform, crs) -> bool (256, 256)
    que rasterice la cartografia sobre ese chip. Para desactivar la mascara: --mask none.
    """
    if args.mask == "synthetic":
        return lambda row, col, transform, crs: chipmask.synthetic_mask(row, col)
    return None


def prepare(args):
    rng = random.Random(args.seed)
    mask_fn = make_mask_fn(args)
    scenes = search_scenes(args.bbox, args.dates, args.max_scene_cloud, args.scenes)
    if not scenes:
        sys.exit("Earth Search sin escenas con esos filtros (amplia --dates o --max-scene-cloud)")
    per_scene = math.ceil(args.n / len(scenes))
    payloads = []
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        for feat in scenes:
            if len(payloads) >= args.n:
                break
            print(f"  escena {feat['id']} (nubes {feat['properties'].get('eo:cloud_cover')}%)")
            want = min(per_scene, args.n - len(payloads))
            for c in pick_chips(feat, args.type, args.bbox, want, random.Random(rng.random()),
                                use_scl=not args.no_scl, max_cloud=args.max_chip_cloud,
                                min_theme=0.0 if mask_fn else args.min_theme,
                                max_tries=args.max_tries, bail=args.bail,
                                mask_fn=mask_fn, min_mask=args.min_mask):
                payloads.append((task_name(args.type, c),
                                 build_payload(args.type, feat, c, args.method, args.region,
                                                  inline=not args.no_inline,
                                                  mask_source=args.mask if mask_fn else None)))
    return payloads


def probe(payloads):
    """Calcula el metodo del cliente sobre cada tarea preparada (sin insertar nada)."""
    try:
        from client import chip_posidonia
    except ImportError:
        import chip_posidonia
    print("\n--probe: resultado del cliente sobre cada chip")
    for name, p in payloads:
        try:
            o = chip_posidonia.compute(p)
        except Exception as e:  # noqa: BLE001
            print(f"  {name}: ERROR {e}")
            continue
        pct = 100 * o["n_posidonia"] / o["n_valid"]
        print(f"  {name}: {o['n_posidonia']:>6} px posidonia ({pct:5.1f} % de validos) "
              f"= {o['value'] / 1e6:.3f} km2  [{o['method']}]")


async def insert(payloads, args):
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
            db.add(Task(name=name, theme=args.theme, payload=json.dumps(p, separators=(",", ":")),
                        status="pending", created_at=now,
                        required_confirmations=args.confirmations))
            created += 1
        await db.commit()
    return created


def main(argv=None):
    ap = argparse.ArgumentParser(description="Seed de tareas NDVI/Posidonia por chips")
    ap.add_argument("--type", required=True, choices=["ndvi", "posidonia"])
    ap.add_argument("--bbox", type=float, nargs=4, required=True,
                    metavar=("MIN_LON", "MIN_LAT", "MAX_LON", "MAX_LAT"))
    ap.add_argument("--dates", default="2026-05-01/2026-09-30")
    ap.add_argument("--n", type=int, default=5, help="numero total de tareas")
    ap.add_argument("--scenes", type=int, default=3, help="escenas candidatas (menos nubes primero)")
    ap.add_argument("--max-scene-cloud", type=float, default=10.0)
    ap.add_argument("--max-chip-cloud", type=float, default=0.02,
                    help="fraccion maxima de nube/sombra SCL por chip")
    ap.add_argument("--min-theme", type=float, default=None,
                    help="fraccion minima de tierra (ndvi) o agua (posidonia) por SCL")
    ap.add_argument("--no-scl", action="store_true", help="solo filtro de ceros")
    ap.add_argument("--max-tries", type=int, default=60, help="chips probados por escena")
    ap.add_argument("--bail", type=int, default=20,
                    help="rechazos SCL sin ningun chip aceptado antes de saltar de escena")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--method", default=None,
                    help="nombre del metodo de calculo (ndvi: ecoclock-ndvi-chip/1)")
    ap.add_argument("--region", default=None)
    ap.add_argument("--theme", default=None, help="Task.theme (debe coincidir con la campana)")
    ap.add_argument("--confirmations", type=int, default=3)
    ap.add_argument("--no-inline", action="store_true",
                    help="no incluir los píxeles en el payload (el cliente leería el COG)")
    ap.add_argument("--mask", choices=["none", "synthetic"], default="none",
                    help="posidonia: none = opcion A (solo bandas); synthetic = mascara de "
                         "PRUEBA (opcion B). La mascara real se anade cuando haya licencia")
    ap.add_argument("--min-mask", type=float, default=0.05,
                    help="fraccion minima del chip cubierta por la mascara (con --mask)")
    ap.add_argument("--allow-synthetic", action="store_true",
                    help="permite INSERTAR tareas con mascara sintetica (solo para pruebas)")
    ap.add_argument("--thresholds", default=None,
                    help='posidonia: JSON con umbrales, p. ej. \'{"nir_max": 250}\'')
    ap.add_argument("--probe", action="store_true",
                    help="posidonia: calcula el resultado del cliente sobre cada chip e imprime "
                         "n_posidonia (no inserta nada; util con --dry-run)")
    ap.add_argument("--export", metavar="FICHERO.jsonl",
                    help="no toca la base de datos: escribe las tareas en un JSONL (una por linea) "
                         "para importarlas luego en el servidor con import_tasks_jsonl.py")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    args.theme = args.theme or THEME_DEFAULT.get(args.type)

    if args.method is None:
        if args.type == "ndvi":
            args.method = "ecoclock-ndvi-chip/1"
        else:  # posidonia: el metodo lo fija la opcion (con o sin mascara)
            args.method = (POSIDONIA_METHOD_MASK if args.mask != "none"
                           else POSIDONIA_METHOD_BANDS)
    if args.type == "ndvi" and args.mask != "none":
        sys.exit("--mask solo aplica a posidonia")
    if args.thresholds:
        POSIDONIA_THRESHOLDS.update(json.loads(args.thresholds))
    if args.mask == "synthetic" and not args.dry_run and not args.allow_synthetic:
        sys.exit("Mascara sintetica: solo para pruebas. Usa --dry-run (o --allow-synthetic "
                 "en una base local; nunca en produccion).")
    if args.type == "posidonia" and not args.dry_run and not args.theme:
        sys.exit("--theme es obligatorio para posidonia (debe coincidir con la campana)")

    payloads = prepare(args)
    if not payloads:
        print("\nNingun chip elegible; nada que insertar.")
        return 1
    for name, p in payloads:
        kb = len(json.dumps(p, separators=(",", ":"))) // 1024
        print(f"  {name}: {p['input_hash'][:12]} bbox {p['bbox']['min_lon']},"
              f"{p['bbox']['min_lat']}  payload {kb} KB")
    if args.probe:
        if args.type != "posidonia":
            sys.exit("--probe solo aplica a posidonia")
        probe(payloads)
    if args.dry_run:
        print(f"\n(dry-run) {len(payloads)} tareas preparadas, nada insertado")
        return 0
    if args.export:
        with open(args.export, "w", encoding="utf-8") as fh:
            for name, p in payloads:
                fh.write(json.dumps({"name": name, "theme": args.theme, "payload": p,
                                     "required_confirmations": args.confirmations},
                                    separators=(",", ":")) + "\n")
        print(f"\nOK: {len(payloads)} tareas exportadas a {args.export} (nada insertado)")
        return 0
    print(f"\nOK: {asyncio.run(insert(payloads, args))} tareas insertadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
