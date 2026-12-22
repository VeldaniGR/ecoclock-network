"""Endpoints publicos del Eco'clock Balance.

Colocar en server/app/api/balance.py y registrar en main:
    from app.api import balance
    app.include_router(balance.router)
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.db.database import AsyncSessionLocal
from app.services.balance_core import compute_public_balance, load_factors

router = APIRouter(prefix="/api/balance", tags=["balance"])

TTL_SECONDS = 600
_cache: dict[str, Any] = {"t": 0.0, "data": None}


async def get_task_stats(temas: list[str]) -> dict[str, Any]:
    """Estadísticas públicas con el modelo de confirmaciones múltiples.

    - por_tema / total: tareas con al menos un resultado.
    - reales: tareas con al menos un resultado REAL (results.is_real).
    - verificadas: tareas confirmadas por el número requerido de usuarios distintos.
    """
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            text("SELECT t.theme, COUNT(DISTINCT t.id) AS n "
                 "FROM tasks t JOIN results r ON r.task_id = t.id "
                 "WHERE t.theme = ANY(:temas) GROUP BY t.theme"),
            {"temas": temas},
        )).all()
        por_tema = {r.theme: int(r.n) for r in rows}

        rows = (await db.execute(
            text("SELECT t.theme, COUNT(DISTINCT t.id) AS n "
                 "FROM tasks t JOIN results r ON r.task_id = t.id "
                 "WHERE r.is_real AND t.theme = ANY(:temas) GROUP BY t.theme"),
            {"temas": temas},
        )).all()
        reales_por_tema = {r.theme: int(r.n) for r in rows}

        rows = (await db.execute(
            text("SELECT theme, COUNT(*) AS n FROM tasks "
                 "WHERE verification_status = 'verified' AND theme = ANY(:temas) "
                 "GROUP BY theme"),
            {"temas": temas},
        )).all()
        verificadas_por_tema = {r.theme: int(r.n) for r in rows}

        resultados_reales = (await db.execute(
            text("SELECT COUNT(*) FROM results r JOIN tasks t ON t.id = r.task_id "
                 "WHERE r.is_real AND t.theme = ANY(:temas)"),
            {"temas": temas},
        )).scalar() or 0

        usuarios = (await db.execute(
            text("SELECT COUNT(DISTINCT r.user_id) FROM results r "
                 "JOIN tasks t ON t.id = r.task_id "
                 "WHERE r.is_real AND t.theme = ANY(:temas)"),
            {"temas": temas},
        )).scalar() or 0

        tiles = (await db.execute(
            text("SELECT COUNT(DISTINCT t.payload::jsonb->>'tile_id') "
                 "FROM tasks t JOIN results r ON r.task_id = t.id "
                 "WHERE r.is_real AND t.theme = 'arctic'"),
        )).scalar() or 0

        unidades = (await db.execute(
            text("SELECT COUNT(DISTINCT t.payload::jsonb->>'unit_id') "
                 "FROM tasks t JOIN results r ON r.task_id = t.id "
                 "WHERE r.is_real AND t.theme = 'biodiversity'"),
        )).scalar() or 0

        # Superficie NDVI verificada: cada chip se cuenta una vez, aunque tenga varias fechas
        chips_ndvi = (await db.execute(
            text("SELECT COUNT(DISTINCT ("
                 "split_part(payload::jsonb->>'tile_id', '_', 1), "
                 "payload::jsonb->'chip'->>'row', "
                 "payload::jsonb->'chip'->>'col')) "
                 "FROM tasks WHERE task_type = 'ndvi' "
                 "AND verification_status = 'verified' "
                 "AND payload::jsonb->'chip' IS NOT NULL"),
        )).scalar() or 0

    return {
        "superficie_verificada": {
            "ndvi_chips": int(chips_ndvi),
            # chip de 256x256 píxeles a 10 m = 6,5536 km2
            "ndvi_km2": round(int(chips_ndvi) * 6.5536, 2),
        },
        "reales": {"total": sum(reales_por_tema.values()), "por_tema": reales_por_tema},
        "por_tema": por_tema,
        "total": sum(por_tema.values()),
        "usuarios": int(usuarios),
        "unidades_unicas": {
            "escenas_sentinel2_arctic": int(tiles),
            "unidades_biodiversidad": int(unidades),
        },
        "verificadas": {
            "total": sum(verificadas_por_tema.values()),
            "por_tema": verificadas_por_tema,
        },
        "confirmaciones": {
            "resultados_reales": int(resultados_reales),
            "requeridas_min": 3,
            "requeridas_max": 5,
        },
    }


@router.get("")
async def balance() -> dict[str, Any]:
    if _cache["data"] and time.time() - _cache["t"] < TTL_SECONDS:
        return _cache["data"]
    try:
        factors = load_factors()
        temas = factors["actividad"]["temas_contabilizados"]
        consultas = factors["negative"]["ia"]["consultas_totales"]
        stats = await get_task_stats(temas)
        data = compute_public_balance(factors, consultas, stats)
        # Campos nuevos (el núcleo de balance no los conoce)
        data["verificadas"] = stats["verificadas"]
        data["superficie_verificada"] = stats["superficie_verificada"]
        data["confirmaciones"] = stats["confirmaciones"]
        _cache.update(t=time.time(), data=data)
        return data
    except Exception:
        if _cache["data"]:
            return {**_cache["data"], "obsoleto": True}
        raise HTTPException(status_code=503, detail="Balance no disponible")


@router.get("/metodologia")
async def metodologia() -> dict[str, Any]:
    return load_factors()
