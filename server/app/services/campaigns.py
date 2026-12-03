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

from sqlalchemy import func, select, and_, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Expedition, ExpeditionParticipant, ExpeditionContribution, ExpeditionScopeProgress, NodeMember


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

async def _user_node_id(db: AsyncSession, user_id: int) -> int | None:
    row = await db.execute(
        select(NodeMember.node_id).where(NodeMember.user_id == user_id).limit(1)
    )
    return row.scalar_one_or_none()


async def get_or_create_scope_progress(
    db: AsyncSession,
    *,
    expedition_id: int,
    node_id: int | None = None,
    user_id: int | None = None,
) -> ExpeditionScopeProgress:
    """Ámbito nodo XOR usuario personal."""
    if (node_id is None) == (user_id is None):
        raise ValueError("Indica exactamente uno de node_id o user_id")

    q = select(ExpeditionScopeProgress).where(
        ExpeditionScopeProgress.expedition_id == expedition_id
    )
    if node_id is not None:
        q = q.where(ExpeditionScopeProgress.node_id == node_id)
    else:
        q = q.where(
            ExpeditionScopeProgress.user_id == user_id,
            ExpeditionScopeProgress.node_id.is_(None),
        )
    existing = (await db.execute(q)).scalar_one_or_none()
    if existing:
        return existing

    now = _now()
    row = ExpeditionScopeProgress(
        expedition_id=expedition_id,
        node_id=node_id,
        user_id=user_id if node_id is None else None,
        current_value=0,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    return row


async def get_scope_progress_for_user(
    db: AsyncSession, expedition_id: int, user_id: int
) -> ExpeditionScopeProgress | None:
    """Progreso visible: del nodo si pertenece a uno; si no, el personal."""
    node_id = await _user_node_id(db, user_id)
    q = select(ExpeditionScopeProgress).where(
        ExpeditionScopeProgress.expedition_id == expedition_id
    )
    if node_id is not None:
        q = q.where(ExpeditionScopeProgress.node_id == node_id)
    else:
        q = q.where(
            ExpeditionScopeProgress.user_id == user_id,
            ExpeditionScopeProgress.node_id.is_(None),
        )
    return (await db.execute(q)).scalar_one_or_none()


async def bump_user_contribution(
    db: AsyncSession,
    *,
    expedition_id: int,
    user_id: int,
    node_id: int | None,
) -> None:
    now = _now()
    q = select(ExpeditionContribution).where(
        ExpeditionContribution.expedition_id == expedition_id,
        ExpeditionContribution.user_id == user_id,
    )
    if node_id is None:
        q = q.where(ExpeditionContribution.node_id.is_(None))
    else:
        q = q.where(ExpeditionContribution.node_id == node_id)

    row = (await db.execute(q)).scalar_one_or_none()
    if row:
        row.amount = int(row.amount or 0) + 1
        row.updated_at = now
    else:
        db.add(
            ExpeditionContribution(
                expedition_id=expedition_id,
                user_id=user_id,
                node_id=node_id,
                amount=1,
                updated_at=now,
            )
        )


async def contribution_amount(
    db: AsyncSession,
    *,
    expedition_id: int,
    user_id: int,
    node_id: int | None,
) -> int:
    q = select(ExpeditionContribution.amount).where(
        ExpeditionContribution.expedition_id == expedition_id,
        ExpeditionContribution.user_id == user_id,
    )
    if node_id is None:
        q = q.where(ExpeditionContribution.node_id.is_(None))
    else:
        q = q.where(ExpeditionContribution.node_id == node_id)
    val = (await db.execute(q)).scalar_one_or_none()
    return int(val or 0)


async def on_user_join_node(db: AsyncSession, user_id: int, node_id: int) -> None:
    """Regla 1: al entrar en un nodo se pierde el progreso personal de campañas en marcha."""
    running = await running_campaigns(db)
    if not running:
        return
    exp_ids = [e.id for e in running]
    await db.execute(
        delete(ExpeditionScopeProgress).where(
            ExpeditionScopeProgress.user_id == user_id,
            ExpeditionScopeProgress.node_id.is_(None),
            ExpeditionScopeProgress.expedition_id.in_(exp_ids),
        )
    )
    # Las aportaciones personales de campañas en marcha también se descartan
    await db.execute(
        delete(ExpeditionContribution).where(
            ExpeditionContribution.user_id == user_id,
            ExpeditionContribution.node_id.is_(None),
            ExpeditionContribution.expedition_id.in_(exp_ids),
        )
    )


async def on_user_leave_node(db: AsyncSession, user_id: int, node_id: int) -> None:
    """Regla 2: progreso personal = aportación en el nodo (+ seguirá sumando en solitario).

    El progreso del nodo no se reduce.
    """
    running = await running_campaigns(db)
    now = _now()
    for exp in running:
        amount = await contribution_amount(
            db, expedition_id=exp.id, user_id=user_id, node_id=node_id
        )
        if amount <= 0:
            continue
        personal = await get_or_create_scope_progress(
            db, expedition_id=exp.id, user_id=user_id
        )
        # Parte con la aportación hecha en el nodo (no se apila con un personal previo:
        # al unirse se borró; si re-entra y sale otra vez, se sobrescribe con la
        # aportación de *esta* estancia en el nodo).
        personal.current_value = amount
        personal.updated_at = now
        if personal.current_value >= exp.goal_value and personal.completed_at is None:
            personal.completed_at = now

        # Registrar esa cantidad como aportación personal inicial
        q = select(ExpeditionContribution).where(
            ExpeditionContribution.expedition_id == exp.id,
            ExpeditionContribution.user_id == user_id,
            ExpeditionContribution.node_id.is_(None),
        )
        pers_c = (await db.execute(q)).scalar_one_or_none()
        if pers_c:
            pers_c.amount = amount
            pers_c.updated_at = now
        else:
            db.add(
                ExpeditionContribution(
                    expedition_id=exp.id,
                    user_id=user_id,
                    node_id=None,
                    amount=amount,
                    updated_at=now,
                )
            )
