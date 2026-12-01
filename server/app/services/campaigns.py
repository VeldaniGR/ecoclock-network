"""Campañas superpuestas: qué campaña ve y cuenta cada usuario.

Reglas:
  - Una campaña está "en marcha" si está publicada (is_active), dentro de sus
    fechas y sin completar.
  - Cada usuario participa en UNA campaña en marcha a la vez. Si ya participa en
    alguna, esa es la suya (la primera por orden de llegada).
  - Si no tiene ninguna en marcha, se le asigna la que tenga MENOS participantes
    (desempate: menor progreso, luego la más antigua), para que las campañas con
    menos gente reciban más verificación.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Expedition, ExpeditionParticipant


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _running_conditions(now: datetime) -> tuple:
    return (
        Expedition.is_active.is_(True),
        Expedition.starts_at <= now,
        Expedition.ends_at >= now,
        Expedition.completed_at.is_(None),
    )


async def running_campaigns(db: AsyncSession, now: datetime | None = None) -> list[Expedition]:
    now = now or _now()
    rows = await db.execute(
        select(Expedition)
        .where(*_running_conditions(now))
        .order_by(Expedition.starts_at.asc(), Expedition.id.asc())
    )
    return list(rows.scalars().all())


async def _participant_counts(db: AsyncSession) -> dict[int, int]:
    rows = (
        await db.execute(
            select(ExpeditionParticipant.expedition_id, func.count())
            .group_by(ExpeditionParticipant.expedition_id)
        )
    ).all()
    return {eid: n for eid, n in rows}


def pick_least_participated(
    candidates: list[Expedition], counts: dict[int, int]
) -> Expedition:
    """La campaña con menos participantes; desempate por menor progreso y antigüedad."""
    def key(c: Expedition):
        progress = (c.current_value or 0) / max(c.goal_value or 1, 1)
        return (counts.get(c.id, 0), progress, c.starts_at, c.id)

    return min(candidates, key=key)


async def get_user_campaign(
    db: AsyncSession, user_id: int, *, assign: bool = True
) -> Expedition | None:
    """Campaña en marcha del usuario. Con assign=True, se le asigna una si no tiene."""
    now = _now()

    # 1) Una campaña en marcha en la que ya participa (la primera por orden de llegada)
    mine = await db.execute(
        select(Expedition)
        .join(ExpeditionParticipant, ExpeditionParticipant.expedition_id == Expedition.id)
        .where(ExpeditionParticipant.user_id == user_id, *_running_conditions(now))
        .order_by(ExpeditionParticipant.joined_at.asc(), Expedition.id.asc())
        .limit(1)
    )
    campaign = mine.scalar_one_or_none()
    if campaign or not assign:
        return campaign

    # 2) Si no tiene ninguna, la que tenga menos participantes entre las en marcha
    candidates = await running_campaigns(db, now)
    if not candidates:
        return None
    chosen = pick_least_participated(candidates, await _participant_counts(db))

    db.add(ExpeditionParticipant(user_id=user_id, expedition_id=chosen.id, joined_at=now))
    try:
        await db.commit()
    except IntegrityError:
        # Otra petición del mismo usuario lo asignó a la vez: se vuelve a leer
        await db.rollback()
        return await get_user_campaign(db, user_id, assign=False)
    await db.refresh(chosen)
    return chosen
