"""Verificación por confirmaciones múltiples (de 3 a 5 usuarios distintos).

Reglas:
- Solo cuentan los resultados REALES (is_real_output). Los placeholder no suman.
- Una tarea se da por verificada cuando >= required_confirmations usuarios
  distintos coinciden (dentro de tolerancia) con la mediana.
- Si hay suficientes resultados pero no coinciden, se piden más (hasta
  MAX_CONFIRMATIONS). Al llegar al máximo sin consenso queda 'disputed'.
- Al verificarse, los créditos de los usuarios que coinciden pasan de
  'provisional' a 'consolidated'.
"""
from __future__ import annotations

import json
import statistics
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Credit, Result, Task

# Tipos con cálculo real. Añadir aquí cada tipo cuando su pipeline sea real
# ("posidonia", "arctic_ice"...). Mientras no estén, no se reparten
# ni sus resultados cuentan como reales.
# "ndvi": solo las tareas por chip (payload v2, ver is_real_output).
# Por defecto solo biodiversity. Para pruebas: ECOCLOCK_REAL_TYPES=biodiversity,ndvi,posidonia
REAL_TYPES: set[str] = {
    t.strip().lower()
    for t in os.environ.get("ECOCLOCK_REAL_TYPES", "biodiversity").split(",")
    if t.strip()
}

PLACEHOLDER_METHODS = {"placeholder", "placeholder_fallback"}

# Tipos que solo cuentan como reales si el payload trae la entrada verificable por hash:
# NDVI y Posidonia el chip (payload v2); el hielo del Ártico la rejilla con su grid_sha256.
REQUIRED_PAYLOAD_KEY = {"ndvi": "chip", "posidonia": "chip", "arctic_ice": "grid_sha256"}
# Compatibilidad: nombre antiguo (importado o buscado con grep en otros sitios).
CHIP_ONLY_TYPES = {t for t, k in REQUIRED_PAYLOAD_KEY.items() if k == "chip"}

DEFAULT_CONFIRMATIONS = 3
MAX_CONFIRMATIONS = 5

# Una asignación sin enviar caduca a las 6 h y la tarea vuelve a estar disponible.
ASSIGNMENT_TTL = timedelta(hours=6)

# tipo -> (campo del output a comparar, tolerancia relativa, tolerancia absoluta)
COMPARE: dict[str, tuple[str, float, float]] = {
    "biodiversity": ("value", 0.02, 1.0),
    # Las entradas son idénticas bit a bit (input_hash): solo cabe discrepancia por
    # aritmética (~1e-6) o por tratar mal los píxeles a 0, que esta tolerancia detecta.
    "ndvi": ("ndvi", 0.0, 0.002),
    # Aritmética entera sobre entradas idénticas (input_hash, mask_hash): el área sale exacta
    # (múltiplo de pixel_area_m2 = 100). 1 m² de tolerancia solo evita comparar floats con ==;
    # un píxel de diferencia (100 m²) ya se considera discrepancia.
    "posidonia": ("value", 0.0, 1.0),
    # Misma rejilla (grid_sha256) y mismo código: solo cabe diferencia por el coseno de cada
    # plataforma y por el redondeo a 0,001 km2. 0,01 km2 (o 1e-6 relativo) la absorbe; un
    # cálculo distinto (p. ej. otra fórmula de celda) queda fuera y se marca como disputado.
    "arctic_ice": ("value", 1e-6, 0.01),
}


def utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def task_type_of(payload: dict[str, Any] | None) -> str:
    return str((payload or {}).get("type") or "").lower()


def is_real_output(payload: dict[str, Any] | None, output: dict[str, Any] | None) -> bool:
    """True solo si el tipo tiene cálculo real y el output no es simulado."""
    if task_type_of(payload) not in REAL_TYPES:
        return False
    # NDVI y Posidonia: solo cuentan las tareas por chip. Las antiguas (p. ej. las
    # posidonia-auto-*) llevaban datos inventados y no deben contar aunque el cliente
    # devuelva un method "real".
    needed = REQUIRED_PAYLOAD_KEY.get(task_type_of(payload))
    if needed and not (payload or {}).get(needed):
        return False
    out = output or {}
    if out.get("simulated") is True:
        return False
    method = out.get("method")
    if not method or method in PLACEHOLDER_METHODS:
        return False
    return True


def _num(output_json: str | dict | None, field: str) -> float | None:
    out = output_json
    if isinstance(out, str):
        try:
            out = json.loads(out)
        except Exception:
            return None
    if not isinstance(out, dict):
        return None
    v = out.get(field)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


async def evaluate_task(db: AsyncSession, task: Task) -> str:
    """Reevalúa la tarea. Devuelve 'open', 'verified' o 'disputed'.

    El llamador debe haber hecho flush del Result recién añadido y hace commit después.
    """
    spec = COMPARE.get(task.task_type or "")
    if not spec:
        return "open"
    field, rel_tol, abs_tol = spec

    rows = (
        await db.execute(
            select(Result)
            .where(Result.task_id == task.id, Result.is_real.is_(True))
            .order_by(Result.id)
        )
    ).scalars().all()

    # Un resultado por usuario (el primero)
    by_user: dict[int, Result] = {}
    for r in rows:
        if r.user_id is not None and r.user_id not in by_user:
            by_user[r.user_id] = r

    items = [(r, _num(r.output, field)) for r in by_user.values()]
    items = [(r, v) for r, v in items if v is not None]

    target = task.required_confirmations or DEFAULT_CONFIRMATIONS
    if len(items) < target:
        return "open"

    med = statistics.median([v for _, v in items])
    for r, v in items:
        r.agrees = abs(v - med) <= max(abs_tol, rel_tol * max(abs(v), abs(med)))

    agreeing = [r for r, _ in items if r.agrees]
    now = utcnow_naive()

    if len(agreeing) >= target:
        task.verification_status = "verified"
        task.verified_at = now
        task.status = "done"
        task.completed_at = now
        await db.execute(
            update(Credit)
            .where(
                Credit.task_id == task.id,
                Credit.user_id.in_([r.user_id for r in agreeing]),
                Credit.state == "provisional",
            )
            .values(state="consolidated", consolidated_at=now)
        )
        return "verified"

    if len(items) >= MAX_CONFIRMATIONS:
        task.verification_status = "disputed"
        task.status = "done"
        task.completed_at = now
        return "disputed"

    return "open"
