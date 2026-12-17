"""Máscara de chip de Eco'clock, formato ecoclock-mask/1.

Una máscara es una rejilla 256x256 de 0/1 alineada con un chip (ecoclock-chip/1).
1 = el píxel pertenece a la clase cartografiada (p. ej. pradera de Posidonia).

Serialización (bytes "crudos")
    256*256 bits = 8192 bytes. Píxel i = fila*256 + columna; byte i//8, bit (7 - i%8),
    es decir, MSB primero, filas de izquierda a derecha (np.packbits, bitorder="big").

Hash
    SHA-256 de:
        cabecera UTF-8 terminada en "\\n":
            "ecoclock-mask/1;chip=<input_hash del chip>;size=256;bits=msb-first,row-major"
        los 8192 bytes crudos
    Al llevar el input_hash del chip, una máscara no puede reutilizarse en otro chip.

En la tarea (payload["mask"]):
    {"format": "ecoclock-mask/1", "hash": "<sha256>", "source": "<origen>",
     "encoding": "zlib+base64", "raw_bytes": 8192, "data": "<...>"}

Solo necesita numpy y hashlib (portable a Dart).
"""
from __future__ import annotations

import base64
import hashlib
import zlib

import numpy as np

FORMAT = "ecoclock-mask/1"
CHIP = 256
RAW_BYTES = CHIP * CHIP // 8  # 8192


def pack(mask) -> bytes:
    """bool/0-1 (256,256) -> 8192 bytes."""
    a = np.asarray(mask)
    if a.shape != (CHIP, CHIP):
        raise ValueError(f"máscara con forma inesperada: {a.shape}")
    return np.packbits((a != 0).astype(np.uint8).ravel(), bitorder="big").tobytes()


def unpack(raw: bytes) -> np.ndarray:
    """8192 bytes -> bool (256,256)."""
    if len(raw) != RAW_BYTES:
        raise ValueError("máscara con tamaño inesperado")
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8), bitorder="big")
    return bits.reshape(CHIP, CHIP).astype(bool)


def mask_hash(input_hash: str, mask) -> str:
    if not input_hash or any(ch in input_hash for ch in ";,\n\r"):
        raise ValueError(f"input_hash inválido: {input_hash!r}")
    h = hashlib.sha256()
    h.update(f"{FORMAT};chip={input_hash};size={CHIP};bits=msb-first,row-major\n".encode("utf-8"))
    h.update(pack(mask))
    return h.hexdigest()


def encode_mask(mask) -> dict:
    raw = pack(mask)
    return {"format": FORMAT, "encoding": "zlib+base64", "raw_bytes": len(raw),
            "data": base64.b64encode(zlib.compress(raw, 9)).decode("ascii")}


def decode_mask(d: dict) -> np.ndarray:
    """Decodifica payload["mask"] -> bool (256,256) (sin comprobar el hash)."""
    if d.get("format") != FORMAT:
        raise ValueError(f"formato de máscara no soportado: {d.get('format')!r}")
    if d.get("encoding") != "zlib+base64":
        raise ValueError(f"encoding de máscara no soportado: {d.get('encoding')!r}")
    if d.get("raw_bytes") != RAW_BYTES:
        raise ValueError("máscara con tamaño inesperado")
    raw = zlib.decompressobj().decompress(base64.b64decode(d["data"]), RAW_BYTES + 1)
    if len(raw) != RAW_BYTES:
        raise ValueError("máscara corrupta (tamaño tras descomprimir)")
    return unpack(raw)


def synthetic_mask(row: int, col: int) -> np.ndarray:
    """Máscara SINTÉTICA de prueba (disco centrado). Solo enteros: reproducible en Dart.

    radio = 40 + 20 * ((row + col) % 4); píxel = 1 si (x-128)^2 + (y-128)^2 < radio^2.
    NO es cartografía real: los resultados que se calculen con ella no valen nada.
    """
    r = 40 + 20 * ((row + col) % 4)
    y, x = np.mgrid[0:CHIP, 0:CHIP].astype(np.int64)
    return ((x - 128) ** 2 + (y - 128) ** 2) < r * r
