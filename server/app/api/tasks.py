"""Endpoints de tareas: descarga y envío de resultados (con confirmaciones múltiples)."""
from datetime import datetime, timezone
import json
import random

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.config import settings
from app.db.database import get_db
from app.db.models import Credit, Result, Task, TaskAssignment, User
from app.schemas.task import ResultResponse, TaskResponse, TaskSubmit
from app.services.campaigns import get_user_campaign
from app.services.verification import (
    ASSIGNMENT_TTL,
    MAX_CONFIRMATIONS,
    REAL_TYPES,
    evaluate_task,
    is_real_output,
    utcnow_naive,
)

router = APIRouter()

# Tipos que se ofrecen a un cliente que NO declara ?types= (APK, CLI y GUI antiguas).
# Los clientes nuevos piden explícitamente lo que saben resolver, p. ej.
# GET /tasks/next?types=biodiversity,ndvi. El servidor usa la intersección con REAL_TYPES.
LEGACY_TYPES: frozenset[str] = frozenset({"biodiversity"})


def _allowed_types(types: str | None) -> set[str]:
    """Tipos que este cliente puede recibir: lo que pide ∩ REAL_TYPES."""
    wanted = {t.strip().lower() for t in (types or "").split(",") if t.strip()}
    return (wanted or set(LEGACY_TYPES)) & REAL_TYPES

# NOTA: se eliminaron _create_dummy_ndvi_task y _ensure_pending_tasks. Rellenaban la cola
# con tareas sintéticas (bandas inventadas, fungi sin bbox...) que acababan en placeholder.
# Las tareas deben crearse solo con los seeds reales.


async def _bump_expedition_progress(
    db: AsyncSession,
    task_payload: dict | str | None,
    user_id: int | None = None,
    task_theme: str | None = None,
) -> dict | None:
    """Incrementa el progreso del ámbito del usuario (nodo o personal).

    - Con nodo: suma al progreso compartido del nodo.
    - Sin nodo: suma solo a su progreso personal.
    - Expedition.current_value sigue como agregado global (admin/métricas).
    """
    from datetime import datetime, timezone
    from app.db.models import Expedition, Node, NodeMember
    from app.services.campaigns import (
        bump_user_contribution,
        get_or_create_scope_progress,
        _user_node_id,
    )

    if not user_id:
        return None

    payload = task_payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    task_type = payload.get("type") or payload.get("task_type")
    if not task_type:
        return None

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    exp = await get_user_campaign(db, user_id)
    if not exp:
        return None
    if exp.theme and exp.theme != task_theme:
        return None
    if exp.task_type and exp.task_type != task_type:
        return None

    node_id = await _user_node_id(db, user_id)
    if node_id is not None:
        scope = await get_or_create_scope_progress(
            db, expedition_id=exp.id, node_id=node_id
        )
    else:
        scope = await get_or_create_scope_progress(
            db, expedition_id=exp.id, user_id=user_id
        )

    scope.current_value = int(scope.current_value or 0) + 1
    scope.updated_at = now
    await bump_user_contribution(
        db, expedition_id=exp.id, user_id=user_id, node_id=node_id
    )

    # Agregado global (no es el progreso que ve el usuario)
    exp.current_value = int(exp.current_value or 0) + 1

    celebration = None
    just_completed_scope = (
        scope.current_value >= exp.goal_value and scope.completed_at is None
    )
    if just_completed_scope:
        scope.completed_at = now
        celebration = {
            "expedition_slug": exp.slug,
            "expedition_name": exp.name,
            "reward_frame": exp.reward_frame,
            "reward_badge_id": exp.reward_badge_id,
            "just_completed": True,
            "scope": "node" if node_id is not None else "personal",
            "scope_current_value": scope.current_value,
            "goal_value": exp.goal_value,
        }
        # Marco en el nodo solo si el ámbito es de nodo
        if node_id is not None and exp.reward_frame:
            node_r = await db.execute(select(Node).where(Node.id == node_id))
            node = node_r.scalar_one_or_none()
            if node:
                frames = []
                if node.unlocked_frames:
                    try:
                        frames = json.loads(node.unlocked_frames)
                    except Exception:
                        frames = []
                if not isinstance(frames, list):
                    frames = []
                if exp.reward_frame not in frames:
                    frames.append(exp.reward_frame)
                    node.unlocked_frames = json.dumps(frames)
                if not node.logo_frame:
                    node.logo_frame = exp.reward_frame
                celebration["node_id"] = node.id
                celebration["unlocked_frame"] = exp.reward_frame

        # Marca global completada la primera vez que *algún* ámbito llega a la meta
        #if exp.completed_at is None:
        #    exp.completed_at = now

    await db.commit()
    return celebration


def _available_query(user_id: int, stale, theme: str | None, allowed: set[str]):
    """Tareas abiertas que este usuario puede confirmar.

    Una tarea admite más asignaciones mientras (resultados reales + asignaciones vivas)
    sea menor que lo que necesita: required_confirmations, o hasta MAX_CONFIRMATIONS si
    ya hay suficientes resultados pero no coinciden.
    """
    real_count = (
        select(func.count(Result.id))
        .where(Result.task_id == Task.id, Result.is_real.is_(True))
        .correlate(Task)
        .scalar_subquery()
    )
    active_count = (
        select(func.count(TaskAssignment.id))
        .where(
            TaskAssignment.task_id == Task.id,
            TaskAssignment.submitted_at.is_(None),
            TaskAssignment.assigned_at > stale,
        )
        .correlate(Task)
        .scalar_subquery()
    )
    wanted = case(
        (real_count < Task.required_confirmations, Task.required_confirmations),
        else_=MAX_CONFIRMATIONS,
    )
    mine = select(TaskAssignment.task_id).where(TaskAssignment.user_id == user_id)

    q = select(Task).where(
        Task.verification_status == "open",
        Task.task_type.in_(sorted(allowed)),
        Task.id.not_in(mine),
        (real_count + active_count) < wanted,
    )
    if theme:
        q = q.where(Task.theme == theme)
    # Primero las que ya tienen más confirmaciones (se cierran antes), luego por id
    return (
        q.order_by(real_count.desc(), Task.id)
        .limit(1)
        .with_for_update(skip_locked=True, of=Task)
    )


@router.get("/next", response_model=TaskResponse)
async def get_next_task(
    types: str | None = Query(
        None,
        description="Tipos que el cliente sabe resolver, separados por comas "
        "(p. ej. biodiversity,ndvi). Sin él solo se ofrece biodiversity.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Devuelve la tarea en curso del usuario o le asigna una nueva que pueda confirmar."""
    now = utcnow_naive()
    stale = now - ASSIGNMENT_TTL
    allowed = _allowed_types(types)
    if not allowed:
        raise HTTPException(
            status_code=404,
            detail="No hay tareas disponibles ahora mismo. Vuelve a intentarlo más tarde.",
        )

    # 1) Si ya tiene una tarea asignada sin enviar, se le devuelve la misma
    #    (antes cada llamada a /next dejaba una tarea nueva atascada en 'assigned').
    own = await db.execute(
        select(Task)
        .join(TaskAssignment, TaskAssignment.task_id == Task.id)
        .where(
            TaskAssignment.user_id == current_user.id,
            TaskAssignment.submitted_at.is_(None),
            TaskAssignment.assigned_at > stale,
            Task.verification_status == "open",
            Task.task_type.in_(sorted(allowed)),
        )
        .order_by(TaskAssignment.id)
        .limit(1)
    )
    task = own.scalar_one_or_none()

    # 2) Si no, una nueva: primero de la temática de su campaña, luego cualquiera
    if task is None:
        campaign = await get_user_campaign(db, current_user.id)
        theme = campaign.theme if campaign else None

        async def pick(theme_, types_):
            query = _available_query(current_user.id, stale, theme_, types_)
            return (await db.execute(query)).scalar_one_or_none()

        # Con la campaña de hongos: 70 % B, 15 % A, 15 % N
        if theme == "biodiversity":
            slot = random.choices(["biodiversity", "arctic_ice", "ndvi"], weights=[70, 15, 15])[0]
            if slot == "arctic_ice" and slot in allowed:
                task = await pick("arctic", {slot})
            elif slot == "ndvi" and slot in allowed:
                task = await pick("forest", {slot})

        # Campaña primero y, si no queda nada, cualquiera
        if task is None and theme:
            task = await pick(theme, allowed)
        if task is None:
            task = await pick(None, allowed)
        if task is None:
            raise HTTPException(
                status_code=404,
                detail="No hay tareas disponibles ahora mismo. Vuelve a intentarlo más tarde.",
            )

        db.add(TaskAssignment(task_id=task.id, user_id=current_user.id, assigned_at=now))
        task.status = "assigned"
        task.user_id = current_user.id  # último asignado (compatibilidad con otros módulos)
        task.assigned_at = now
        await db.commit()
        await db.refresh(task)

    if isinstance(task.payload, str):
        task.payload = json.loads(task.payload)

    return task


@router.post("/submit", response_model=ResultResponse, status_code=201)
async def submit_result(
    submission: TaskSubmit,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Recibe el resultado de una tarea procesada por el cliente."""
    task = (
        await db.execute(select(Task).where(Task.id == submission.task_id))
    ).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Tarea no encontrada")

    assignment = (
        await db.execute(
            select(TaskAssignment).where(
                TaskAssignment.task_id == task.id,
                TaskAssignment.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if assignment is None:
        raise HTTPException(status_code=403, detail="Esta tarea no te pertenece")
    if assignment.submitted_at is not None:
        raise HTTPException(status_code=409, detail="Ya enviaste el resultado de esta tarea")
    if task.verification_status != "open":
        raise HTTPException(status_code=409, detail="Esta tarea ya fue verificada")

    from app.services.validate_output import OutputValidationError, validate_output

    try:
        _payload = task.payload
        if isinstance(_payload, str):
            _payload = json.loads(_payload)
        validated = validate_output(_payload, submission.output)
    except OutputValidationError as e:
        raise HTTPException(status_code=422, detail=f"Output inválido: {e}") from e
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Output no válido: {e}") from e

    real = is_real_output(_payload, validated)
    now = utcnow_naive()

    result_row = Result(
        task_id=task.id,
        user_id=current_user.id,
        output=json.dumps(validated),
        compute_time_sec=submission.compute_time_sec,
        client=submission.client,
        client_mode=submission.client_mode,
        is_real=real,
    )
    db.add(result_row)
    assignment.submitted_at = now

    # Créditos solo por resultados reales; nacen como 'provisional' y se consolidan
    # cuando la tarea queda verificada (evaluate_task).
    if real:
        compute_sec = float(submission.compute_time_sec or 0.0)
        capped = min(max(compute_sec, 0.0), settings.CREDITS_COMPUTE_CAP_SEC)
        amount = round(
            settings.CREDITS_PER_TASK + settings.CREDITS_PER_COMPUTE_SEC * capped, 4
        )
        db.add(
            Credit(
                user_id=current_user.id,
                task_id=task.id,
                amount=amount,
                state="provisional",
            )
        )

    await db.flush()
    if real:
        await evaluate_task(db, task)
    await db.commit()
    await db.refresh(result_row)

    # Progreso de expedición y mapa de impacto: solo con resultados reales
    if real:
        try:
            await _bump_expedition_progress(
                db, task.payload, user_id=current_user.id, task_theme=task.theme
            )
        except Exception:
            pass

        try:
            from app.services.impact_assign import try_assign_hex_from_task

            tile_slug = None
            campaign = await get_user_campaign(db, current_user.id, assign=False)
            if campaign and getattr(campaign, "tile_slug", None):
                tile_slug = campaign.tile_slug
            elif task.theme in ("fungi", "autumn_fungi"):
                tile_slug = "fungi"
            elif task.theme == "arctic":
                tile_slug = "arctic"
            else:
                tile_slug = "fungi"  # campaña actual por defecto

            color_by_tile = {"arctic": "glacier", "fungi": "mushroom"}
            color = color_by_tile.get(tile_slug, "forest")

            await try_assign_hex_from_task(
                db,
                user_id=current_user.id,
                task_payload=task.payload,
                tile_slug=tile_slug,
                color=color,
            )
        except Exception:
            pass

    if isinstance(result_row.output, str):
        result_row.output = json.loads(result_row.output)
    return result_row
