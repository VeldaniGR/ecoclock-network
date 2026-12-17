#!/usr/bin/env python3
"""Calibracion de la opcion A de Posidonia (umbrales sobre bandas). NO inserta nada.

Tres modos (info: diagnostico del raster MEDISEH descargado):

  rank   Ordena los chips de una escena segun la probabilidad media de Posidonia del
         raster MEDISEH (CC BY 3.0, modelo de ~0,004 grados) y propone chips POSITIVOS
         (probabilidad alta, con mar) y NEGATIVOS (probabilidad ~0, mar abierto).
  stats  Para chips concretos, muestrea azul/verde/NIR de los pixeles de agua y dice que
         fraccion pasa cada umbral (y una pequena rejilla de umbrales alternativos).

MEDISEH es un MODELO grueso: sirve para elegir donde mirar, no es verdad de campo.
Descarga del raster (una vez, unos MB; si devuelve XML en vez de TIFF, avisame):
  curl -L -o mediseh_posidonia.tif "https://ows.emodnet-seabedhabitats.eu/geoserver/emodnet_open_maplibrary/wcs?SERVICE=WCS&VERSION=2.0.0&REQUEST=GetCoverage&coverageId=emodnet_open_maplibrary:mediseh_posidonia"

Ejemplos (desde la raiz del repo, con el venv activo):
  python scripts/calibrate_posidonia.py rank  --bbox 2.3 39.3 3.5 40.1 --medi mediseh_posidonia.tif
  python scripts/calibrate_posidonia.py stats --scene S2B_T31SED_20260528T103728_L2A \\
         --chips 0:8,14:9,13:16 --medi mediseh_posidonia.tif
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import from_bounds

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seed_chip_tasks as seed  # noqa: E402  (reutiliza busqueda STAC, geometria y SCL)

chiphash = seed.chiphash
BANDS = seed.BANDS


# ---------------------------------------------------------------- MEDISEH
def medi_scale(ds):
    """1.0 si el raster va de 0 a 1; 100.0 si va de 0 a 100 (se detecta con una vista reducida)."""
    a = _overview(ds)
    if a.size == 0 or float(a.max()) <= 1.0:
        return 1.0
    return 100.0 if float(a.max()) <= 100.0 else 1.0


def _overview(ds, factor=20):
    a = ds.read(1, out_shape=(max(1, ds.height // factor), max(1, ds.width // factor)),
                resampling=rasterio.enums.Resampling.nearest).astype("float64")
    return a[np.isfinite(a) & (a > -1e6) & (a < 1e6)]


def medi_info(ds):
    """Diagnostico del raster: georreferenciacion, rango de valores y valores en puntos conocidos."""
    from rasterio.warp import transform as warp_transform
    print(f"crs {ds.crs}  tamano {ds.width}x{ds.height}  res {ds.res}  dtype {ds.dtypes[0]}  nodata {ds.nodata}")
    print(f"limites {tuple(round(v, 3) for v in ds.bounds)}  (izq, abajo, der, arriba)")
    a = _overview(ds)
    if a.size:
        p = np.percentile(a, [0, 50, 90, 99, 100])
        print(f"vista reducida: {a.size} celdas con valor; min/p50/p90/p99/max = "
              + " / ".join(f"{v:.3g}" for v in p) + f"; en [0,1]: {pct(int(((a >= 0) & (a <= 1)).sum()), a.size):.1f} %")
    else:
        print("vista reducida: SIN celdas con valor (todo nodata/NaN)")
    pts = {"Bahia de Alcudia": (3.20, 39.82), "Pollenca": (3.10, 39.90), "Cabrera": (2.95, 39.15),
           "mar abierto E": (3.80, 39.40), "Menorca N": (4.00, 40.15)}
    for name, (lon, lat) in pts.items():
        for label, (x, y) in (("lon,lat", (lon, lat)), ("lat,lon (axis invertido)", (lat, lon))):
            try:
                xs, ys = warp_transform("EPSG:4326", ds.crs, [x], [y])
                v = next(ds.sample([(xs[0], ys[0])]))[0]
            except Exception as e:  # noqa: BLE001  (fuera del raster)
                v = f"fuera ({type(e).__name__})"
            print(f"  {name:<17} {label:<24} -> {v}")


def medi_stats(ds, bbox, scale=1.0):
    """(media, maximo) de probabilidad MEDISEH dentro del bbox del chip, o (None, None)."""
    b = (bbox["min_lon"], bbox["min_lat"], bbox["max_lon"], bbox["max_lat"])
    if ds.crs and ds.crs.to_epsg() != 4326:
        from rasterio.warp import transform_bounds
        b = transform_bounds("EPSG:4326", ds.crs, *b, densify_pts=21)
    win = from_bounds(*b, ds.transform).round_offsets().round_lengths()
    if win.width < 1 or win.height < 1:
        win = rasterio.windows.Window(win.col_off, win.row_off, max(1, win.width), max(1, win.height))
    a = ds.read(1, window=win, boundless=True, fill_value=np.nan).astype("float64") / scale
    a = a[np.isfinite(a) & (a >= 0.0) & (a <= 1.0)]
    return (float(a.mean()), float(a.max())) if a.size else (None, None)


# ------------------------------------------------------------------ escenas
def get_scene(scene_id):
    r = seed._post(seed.E84_SEARCH, {"collections": [seed.COLLECTION], "ids": [scene_id], "limit": 1})
    feats = r.get("features", [])
    if not feats:
        sys.exit(f"Escena {scene_id} no encontrada en Earth Search")
    return feats[0]


def best_scene_per_tile(bbox, dates, max_cloud, limit=10):
    out, seen = [], set()
    for f in seed.search_scenes(bbox, dates, max_cloud, limit):
        tile = seed.tile_and_day(f["properties"]["s2:product_uri"].replace(".SAFE", ""))[0]
        if tile not in seen:
            seen.add(tile)
            out.append(f)
    return out


def hrefs_of(feat):
    return {b: feat["assets"][seed.E84_ASSET[b]]["href"] for b in BANDS}


# --------------------------------------------------------------------- rank
def rank(args):
    scenes = [get_scene(args.scene)] if args.scene else best_scene_per_tile(
        args.bbox, args.dates, args.max_scene_cloud)
    with rasterio.open(args.medi) as ds:
        scale = medi_scale(ds)
        if scale != 1.0:
            print(f"(MEDISEH en escala 0-{scale:.0f}: se divide entre {scale:.0f})")
        for feat in scenes:
            hrefs = hrefs_of(feat)
            scl = (feat["assets"].get("scl") or {}).get("href")
            shape, transform, crs = seed.tile_geometry(hrefs["B04"])
            rows, nodata = [], []
            for r, c in seed.chips_in_bbox(transform, crs, shape, args.bbox):
                bb = seed.chip_bbox_4326(transform, crs, r, c)
                mean, mx = medi_stats(ds, bb, scale)
                (rows if mean is not None else nodata).append(
                    {"r": r, "c": c, "bb": bb, "mean": mean, "max": mx})
            print(f"\nEscena {feat['id']}: {len(rows)} chips con dato MEDISEH, "
                  f"{len(nodata)} sin dato (fuera del area modelada)")
            if not rows:
                print("  Sin datos en esta escena/bbox.")
                continue

            def water_info(sel):
                out = []
                for x in sel:
                    fr = seed.scl_fractions(scl, x["r"], x["c"], (6,)) if scl else None
                    if fr is None:
                        continue
                    cloud, water, _dom = fr
                    if cloud <= 0.02:
                        out.append(dict(x, water=water))
                return out

            pos = [x for x in water_info(sorted(rows, key=lambda x: -x["mean"])[: args.n * 4])
                   if x["water"] >= args.min_water and x["mean"] >= args.pos_min][: args.n]
            neg_coast = [x for x in water_info(sorted(rows, key=lambda x: x["mean"])[: args.n * 6])
                         if x["water"] >= args.min_water and x["mean"] <= args.neg_max][: args.n]
            step = max(1, len(nodata) // (args.n * 6))
            open_sea = [x for x in water_info(nodata[::step][: args.n * 6])
                        if x["water"] >= 0.9][: args.n]
            groups = (("POSITIVOS (probabilidad alta)", pos),
                      ("NEGATIVOS COSTEROS (modelado ~0, con mar)", neg_coast),
                      ("MAR ABIERTO sin dato MEDISEH (fuera del area modelada)", open_sea))
            for title, lst in groups:
                print(f"  {title}")
                if not lst:
                    print("    (ninguno con esos filtros: baja --min-water o sube --neg-max)")
                for x in lst:
                    lon = (x["bb"]["min_lon"] + x["bb"]["max_lon"]) / 2
                    lat = (x["bb"]["min_lat"] + x["bb"]["max_lat"]) / 2
                    medi = f"{x['mean']:.2f} max {x['max']:.2f}" if x["mean"] is not None else "sin dato"
                    print(f"    {x['r']}:{x['c']}  medi media {medi}  "
                          f"agua {x['water']:.2f}  centro {lon:.4f},{lat:.4f}")
            ids = ",".join(dict.fromkeys(f"{x['r']}:{x['c']}" for x in pos + neg_coast + open_sea))
            if ids:
                print(f"  -> python scripts/calibrate_posidonia.py stats --scene {feat['id']} "
                      f"--chips {ids} --medi {args.medi}")


# -------------------------------------------------------------------- stats
def chip_stats(arrays, off_dn, thr):
    """Estadisticas de un chip. `arrays` en el orden de BANDS. Misma logica que el cliente."""
    by = dict(zip(BANDS, arrays))
    valid = (by["B02"] != 0) & (by["B03"] != 0) & (by["B08"] != 0)
    blue = by["B02"].astype(np.int64) + off_dn
    green = by["B03"].astype(np.int64) + off_dn
    nir = by["B08"].astype(np.int64) + off_dn
    water = valid & (nir <= thr["nir_max"])
    g_lo = green >= thr["green_min"]
    g_hi = green <= thr["green_max"]
    ratio = green * 1000 >= thr["gb_ratio_min_permille"] * blue
    final = water & g_lo & g_hi & ratio
    return dict(valid=valid, water=water, blue=blue, green=green, nir=nir,
                g_lo=g_lo, g_hi=g_hi, ratio=ratio, final=final)


def pct(a, b):
    return 100.0 * a / b if b else 0.0


def brief_line(name, arrays, off_dn, thr, medi=None):
    """Una linea por chip, para comparar positivos y negativos de un vistazo."""
    s = chip_stats(arrays, off_dn, thr)
    nv, nw = int(s["valid"].sum()), int(s["water"].sum())
    m = "sin dato" if (medi is None or medi[0] is None) else f"{medi[0]:.2f}"
    if nw == 0:
        print(f"  {name:<7} medi {m:>8}  sin agua")
        return
    w = s["water"]
    g = np.percentile(s["green"][w], [25, 50, 75]).astype(int)
    bl = np.maximum(s["blue"], 1)
    gb = int(np.percentile((s["green"][w] * 1000) // bl[w], 50))
    alt = chip_stats(arrays, off_dn, dict(thr, green_max=600, gb_ratio_min_permille=700))["final"].sum()
    print(f"  {name:<7} medi {m:>8}  agua {pct(nw, nv):5.1f}%  verde p25/50/75 {g[0]:>4}/{g[1]:>4}/{g[2]:>4}  "
          f"G/B p50 {gb:>4}  final {pct(int(s['final'].sum()), nw):5.1f}%  alt(600,700) {pct(int(alt), nw):5.1f}%")


def report_chip(name, arrays, off_dn, thr, medi=None):
    s = chip_stats(arrays, off_dn, thr)
    nv, nw = int(s["valid"].sum()), int(s["water"].sum())
    medi_txt = ("" if medi is None else
                f"   MEDISEH media {medi[0]:.2f} max {medi[1]:.2f}" if medi[0] is not None
                else "   MEDISEH: sin dato")
    print(f"\n=== chip {name}{medi_txt}")
    print(f"  validos {nv}   agua (NIR<={thr['nir_max']}): {nw} ({pct(nw, nv):.1f} % de validos)")
    if nw == 0:
        print("  sin pixeles de agua: nada que calibrar aqui")
        return
    w = s["water"]
    print("  percentiles de pixeles de agua (reflectancia*1e4, offset aplicado)")
    print("            p5    p25    p50    p75    p95")
    for label, arr in (("azul B02", s["blue"]), ("verde B03", s["green"]), ("NIR  B08", s["nir"])):
        p = np.percentile(arr[w], [5, 25, 50, 75, 95]).astype(int)
        print(f"  {label:<9}" + "".join(f"{v:>7}" for v in p))
    gb = (s["green"][w & (s["blue"] > 0)] * 1000) // s["blue"][w & (s["blue"] > 0)]
    if gb.size:
        p = np.percentile(gb, [5, 25, 50, 75, 95]).astype(int)
        print(f"  {'G/B o/oo':<9}" + "".join(f"{v:>7}" for v in p))
    print("  fraccion de pixeles de agua que pasa cada criterio (solo, y acumulado)")
    acc = w.copy()
    for label, key in ((f"verde >= {thr['green_min']}", "g_lo"), (f"verde <= {thr['green_max']}", "g_hi"),
                       (f"G/B >= {thr['gb_ratio_min_permille']} o/oo", "ratio")):
        acc &= s[key]
        print(f"    {label:<18} solo {pct(int((w & s[key]).sum()), nw):5.1f} %   "
              f"acumulado {pct(int(acc.sum()), nw):5.1f} %")
    print(f"  => Posidonia (opcion A): {int(s['final'].sum())} px = {pct(int(s['final'].sum()), nv):.2f} % de validos")
    # histograma del verde en agua
    edges = list(range(0, 1001, 100))
    h, _ = np.histogram(np.clip(s["green"][w], 0, 999), bins=edges)
    print("  histograma del verde en agua (cada 100):")
    for lo, n in zip(edges[:-1], h):
        lab = f"{lo:>4}-{lo + 99:<4}" if lo < 900 else "  >=900  "
        print(f"    {lab} {'#' * int(40 * n / max(1, h.max())):<40} {pct(int(n), nw):5.1f} %")
    # rejilla alternativa
    print("  rejilla: % del agua que daria Posidonia con otros umbrales (filas green_max, columnas G/B min)")
    ratios, gmaxs = (700, 800, 900, 1000), (450, 600, 800)
    print("   green_max " + "".join(f"{r:>8}" for r in ratios))
    for gm in gmaxs:
        cells = []
        for rt in ratios:
            t2 = dict(thr, green_max=gm, gb_ratio_min_permille=rt)
            cells.append(pct(int(chip_stats(arrays, off_dn, t2)["final"].sum()), nw))
        print(f"   {gm:>9} " + "".join(f"{v:>7.1f}%" for v in cells))


def stats(args):
    feat = get_scene(args.scene)
    hrefs = hrefs_of(feat)
    shape, transform, crs = seed.tile_geometry(hrefs["B04"])
    thr = dict(seed.POSIDONIA_THRESHOLDS)
    if args.thresholds:
        thr.update(json.loads(args.thresholds))
    off_dn = seed.RADIOMETRY["offset_dn"]
    medi_ds = rasterio.open(args.medi) if args.medi else None
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
            for spec in args.chips.split(","):
                r, c = (int(v) for v in spec.split(":"))
                arrays = chiphash.read_chip(hrefs, BANDS, r, c)
                medi = medi_stats(medi_ds, seed.chip_bbox_4326(transform, crs, r, c), medi_scale(medi_ds)) if medi_ds else None
                (brief_line if args.brief else report_chip)(f"{r}:{c}", arrays, off_dn, thr, medi)
    finally:
        if medi_ds:
            medi_ds.close()
    print(f"\numbrales usados: {thr}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Calibracion de Posidonia (opcion A)")
    ap.add_argument("mode", choices=["rank", "stats", "info"])
    ap.add_argument("--medi", help="raster MEDISEH (GeoTIFF) descargado")
    ap.add_argument("--bbox", type=float, nargs=4, metavar=("MIN_LON", "MIN_LAT", "MAX_LON", "MAX_LAT"),
                    default=[2.3, 39.3, 3.5, 40.1])
    ap.add_argument("--dates", default="2026-05-01/2026-09-30")
    ap.add_argument("--max-scene-cloud", type=float, default=10.0)
    ap.add_argument("--scene", help="id STAC de la escena (p. ej. S2B_T31SED_20260528T103728_L2A)")
    ap.add_argument("--chips", help="stats: lista fila:col separada por comas")
    ap.add_argument("--n", type=int, default=4, help="rank: chips por grupo")
    ap.add_argument("--min-water", type=float, default=0.3, help="rank: fraccion minima de agua (SCL) en positivos")
    ap.add_argument("--pos-min", type=float, default=0.5, help="rank: probabilidad minima en positivos")
    ap.add_argument("--neg-max", type=float, default=0.05, help="rank: probabilidad maxima en negativos")
    ap.add_argument("--brief", action="store_true", help="stats: una linea por chip (comparar grupos)")
    ap.add_argument("--thresholds", help='JSON con umbrales a probar, p. ej. \'{"green_max": 600}\'')
    args = ap.parse_args(argv)
    if args.mode == "info":
        if not args.medi:
            sys.exit("info necesita --medi")
        with rasterio.open(args.medi) as ds:
            medi_info(ds)
        return 0
    if args.mode == "rank":
        if not args.medi:
            sys.exit("rank necesita --medi")
        rank(args)
    else:
        if not (args.scene and args.chips):
            sys.exit("stats necesita --scene y --chips")
        stats(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
