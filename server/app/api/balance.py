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


async def get_task_stats(temas: list[str], metodos_reales: list[str]) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            text("SELECT theme, COUNT(*) AS n FROM tasks "
                 "WHERE status = 'done' AND theme = ANY(:temas) GROUP BY theme"),
            {"temas": temas},
        )).all()
        por_tema = {r.theme: int(r.n) for r in rows}

        usuarios = (await db.execute(
            text("SELECT COUNT(DISTINCT user_id) FROM tasks "
                 "WHERE status = 'done' AND theme = ANY(:temas)"),
            {"temas": temas},
        )).scalar() or 0

        tiles = (await db.execute(
            text("SELECT COUNT(DISTINCT payload::jsonb->>'tile_id') FROM tasks "
                 "WHERE status = 'done' AND theme = 'arctic'"),
        )).scalar() or 0

        unidades = (await db.execute(
            text("SELECT COUNT(DISTINCT payload::jsonb->>'unit_id') FROM tasks "
                 "WHERE status = 'done' AND theme = 'biodiversity'"),
        )).scalar() or 0

        reales_por_tema: dict[str, int] = {}
        if metodos_reales:
            rows = (await db.execute(
                text("SELECT t.theme, COUNT(DISTINCT t.id) AS n "
                     "FROM tasks t JOIN results r ON r.task_id = t.id "
                     "WHERE t.status = 'done' "
                     "AND r.output::jsonb->>'method' = ANY(:metodos) "
                     "GROUP BY t.theme"),
                {"metodos": metodos_reales},
            )).all()
            reales_por_tema = {r.theme: int(r.n) for r in rows}

    return {
        "reales": {"total": sum(reales_por_tema.values()), "por_tema": reales_por_tema},
        "por_tema": por_tema,
        "total": sum(por_tema.values()),
        "usuarios": int(usuarios),
        "unidades_unicas": {
            "escenas_sentinel2_arctic": int(tiles),
            "unidades_biodiversidad": int(unidades),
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
        stats = await get_task_stats(temas, factors["actividad"].get("metodos_reales", []))
        data = compute_public_balance(factors, consultas, stats)
        _cache.update(t=time.time(), data=data)
        return data
    except Exception:
        if _cache["data"]:
            return {**_cache["data"], "obsoleto": True}
        raise HTTPException(status_code=503, detail="Balance no disponible")


@router.get("/metodologia")
async def metodologia() -> dict[str, Any]:
    return load_factors()
