"""Hash de chip de Eco'clock, formato ecoclock-chip/1.

Especificación
--------------
Rejilla
    Chips de 256x256 px alineados desde el origen (esquina superior izquierda)
    de la tesela de 10980x10980 px (bandas de 10 m). El chip (row, col) cubre
    las filas [256*row, 256*row+256) y las columnas [256*col, 256*col+256).

Elegibilidad (v1)
    - Solo chips completamente dentro de la tesela: row, col en 0..41.
      Los chips de borde (los que se saldrían de 10980 px) no se generan.
    - Solo chips con como máximo un 1 % de píxeles a 0 (nodata) en cada banda
      (MAX_ZERO_FRACTION). Los ceros sueltos son habituales y no se tocan:
      el hash los incluye tal cual. El cálculo posterior (NDVI, Posidonia)
      debe tratar los píxeles a 0 como nodata.

Hash
    SHA-256 de:
        cabecera UTF-8 terminada en "\\n"
        datos de cada banda, en el orden de la tarea,
        como uint16 little-endian, C-contiguo (filas de izquierda a derecha)
    cabecera = "ecoclock-chip/1;scene=<scene_ref>;row=<r>;col=<c>;size=256;"
               "bands=<b1,b2,...>;dtype=u2le"
    - scene_ref es una cadena opaca que fija el servidor en la tarea (incluye
      la baseline). Cliente y servidor deben usar exactamente la misma.
    - Valores DN crudos: sin escala ni offset.

La parte de hash solo necesita numpy y hashlib; no depende de GDAL, así que
es fácil de portar (p. ej. a Dart para la APK).
"""
import hashlib

import numpy as np

FORMAT = "ecoclock-chip/1"
CHIP = 256
TILE = 10980
MAX_INDEX = TILE // CHIP - 1  # 41
MAX_ZERO_FRACTION = 0.01  # tope de píxeles a 0 por banda para ser elegible


def in_bounds(row, col):
    return 0 <= row <= MAX_INDEX and 0 <= col <= MAX_INDEX


def window(row, col):
    """(row_off, col_off, height, width) del chip en la tesela."""
    if not in_bounds(row, col):
        raise ValueError(f"chip fuera de la tesela o de borde: ({row}, {col})")
    return (CHIP * row, CHIP * col, CHIP, CHIP)


def is_eligible(arrays):
    """True si todas las bandas son uint16 256x256 y los ceros no superan el tope."""
    return all(
        a.dtype == np.uint16
        and a.shape == (CHIP, CHIP)
        and float((a == 0).mean()) <= MAX_ZERO_FRACTION
        for a in arrays
    )


def _check_token(name, value):
    if not value or any(ch in value for ch in ";,\n\r"):
        raise ValueError(f"{name} inválido: {value!r}")


def chip_hash(scene_ref, row, col, bands, arrays):
    """Devuelve el SHA-256 (hex) del chip. `arrays` va en el orden de `bands`."""
    _check_token("scene_ref", scene_ref)
    if not bands or len(bands) != len(arrays):
        raise ValueError("bands y arrays deben tener la misma longitud (>0)")
    for b in bands:
        _check_token("banda", b)
    if not in_bounds(row, col):
        raise ValueError(f"chip fuera de la tesela o de borde: ({row}, {col})")

    h = hashlib.sha256()
    header = (
        f"{FORMAT};scene={scene_ref};row={row};col={col};size={CHIP};"
        f"bands={','.join(bands)};dtype=u2le\n"
    )
    h.update(header.encode("utf-8"))
    for a in arrays:
        if a.dtype != np.uint16 or a.shape != (CHIP, CHIP):
            raise ValueError(f"banda con dtype/forma inesperados: {a.dtype} {a.shape}")
        h.update(np.ascontiguousarray(a, dtype="<u2").tobytes())
    return h.hexdigest()


def read_chip(sources, bands, row, col):
    """Lee el chip con rasterio. `sources` es {banda: ruta_o_URL}.

    Para ajustar opciones de GDAL (p. ej. CPL_VSIL_CURL_CHUNK_SIZE) llámalo
    dentro de `with rasterio.Env(...)`.
    """
    import rasterio
    from rasterio.windows import Window

    r0, c0, h, w = window(row, col)
    arrays = []
    for b in bands:
        with rasterio.open(sources[b]) as ds:
            if (ds.height, ds.width) != (TILE, TILE):
                raise ValueError(f"{b}: tamaño {ds.height}x{ds.width}, se esperaba {TILE}x{TILE}")
            arrays.append(ds.read(1, window=Window(c0, r0, w, h)))
    return arrays
