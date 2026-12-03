from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.core.security import decode_token
from app.db.models import Expedition, User
from app.schemas.expedition import ExpeditionOut
from app.services.campaigns import get_user_campaign, get_scope_progress_for_user

router = APIRouter()


def _to_out(
    e: Expedition,
    *,
    scoped_current: int | None = None,
    scoped_completed_at=None,
) -> ExpeditionOut:
    goal = max(e.goal_value, 1)
    current = e.current_value if scoped_current is None else scoped_current
    progress = min(current / goal, 1.0)
    completed_at = scoped_completed_at if scoped_current is not None else e.completed_at
    is_completed = (
        (completed_at is not None)
        or (current >= e.goal_value)
    )
    return ExpeditionOut(
        id=e.id,
        slug=e.slug,
        name=e.name,
        description=e.description,
        task_type=e.task_type,
        goal_value=e.goal_value,
        current_value=current,
        progress=progress,
        reward_frame=e.reward_frame,
        reward_badge_id=e.reward_badge_id,
        starts_at=e.starts_at,
        ends_at=e.ends_at,
        completed_at=completed_at,
        is_active=e.is_active,
        is_completed=is_completed,
    )


oauth2_optional = OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)


async def get_optional_user(
    token: str | None = Depends(oauth2_optional),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Usuario de la sesión si el cliente envía un token válido; None si no (endpoint público)."""
    if not token:
        return None
    payload = decode_token(token)
    if not payload:
        return None
    username = payload.get("sub")
    if not username:
        return None
    result = await db.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


@router.get("/current", response_model=ExpeditionOut | None)
async def get_current_expedition(
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(get_optional_user),
):
    """Campaña del usuario (una a la vez, por orden de llegada y menor participación).

    Sin sesión, o si el usuario no tiene ninguna campaña en marcha, se devuelve la
    expedición activa en fechas más reciente (comportamiento anterior).
    """
    if user is not None:
        campaign = await get_user_campaign(db, user.id)
        if campaign:
            scope = await get_scope_progress_for_user(db, campaign.id, user.id)
            if scope is not None:
                return _to_out(
                    campaign,
                    scoped_current=scope.current_value,
                    scoped_completed_at=scope.completed_at,
                )
            # Aún no ha validado ninguna tarea en este ámbito
            return _to_out(campaign, scoped_current=0, scoped_completed_at=None)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    result = await db.execute(
        select(Expedition)
        .where(
            Expedition.is_active == True,  # noqa: E712
            Expedition.starts_at <= now,
            Expedition.ends_at >= now,
        )
        .order_by(Expedition.starts_at.desc())
        .limit(1)
    )
    e = result.scalar_one_or_none()
    if not e:
        return None
    return _to_out(e)


@router.get("/", response_model=list[ExpeditionOut])
async def list_expeditions(db: AsyncSession = Depends(get_db)):
    """Listado de expediciones (público)."""
    result = await db.execute(select(Expedition).order_by(Expedition.starts_at.desc()))
    return [_to_out(e) for e in result.scalars().all()]


# ---------------------------------------------------------------------------
# Endpoints personales de expedición (claim + submit-photo)
# ---------------------------------------------------------------------------

from app.api.auth import get_current_user
from app.db.models import User, UserImpactHex
from app.schemas.impact import ClaimExpeditionOut, ImpactHexOut, SubmitPhotoOut


@router.post("/{slug}/claim", response_model=ClaimExpeditionOut)
async def claim_expedition(
    slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Reclama una expedición (marca como claimed).
    Por ahora NO asigna hexágono de forma inteligente (se hará más adelante
    con coordenadas reales de las tareas). Solo registra el claim.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # Verificar que la expedición existe y está activa
    result = await db.execute(
        select(Expedition).where(Expedition.slug == slug)
    )
    expedition = result.scalar_one_or_none()
    if not expedition:
        raise HTTPException(status_code=404, detail="Expedición no encontrada")
    if not expedition.is_active:
        raise HTTPException(status_code=400, detail="Expedición no activa")
    if expedition.starts_at > now or expedition.ends_at < now:
        raise HTTPException(status_code=400, detail="Expedición fuera de fechas")

    # TODO: aquí irá la lógica inteligente de asignación de hexágono
    # por coordenadas de tareas reales. De momento devolvemos sin hex.

    return ClaimExpeditionOut(
        expedition_slug=slug,
        status="claimed",
        assigned_hex=None,
        message=(
            "Expedición reclamada. "
            "La asignación de hexágono por coordenadas se activará en una próxima versión."
        ),
    )


@router.post("/{slug}/submit-photo", response_model=SubmitPhotoOut)
async def submit_photo(
    slug: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Registra que el usuario ha enviado la foto de la actividad exterior.
    (La validación real se hace manualmente / por admin de momento.)
    """
    result = await db.execute(
        select(Expedition).where(Expedition.slug == slug)
    )
    expedition = result.scalar_one_or_none()
    if not expedition:
        raise HTTPException(status_code=404, detail="Expedición no encontrada")

    # Por ahora solo confirmamos la recepción.
    # Más adelante: crear/actualizar UserImpactHex con validated_at = None
    # y un estado "submitted".

    return SubmitPhotoOut(
        expedition_slug=slug,
        status="submitted",
        message=(
            "Foto registrada. "
            "Cuando el equipo la valide recibirás el hexágono y el logro."
        ),
    )
