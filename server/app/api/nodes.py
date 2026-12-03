import json
"""Endpoints de Nodos Ciudadanos."""
import secrets
import string
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File
from app.services.email import send_node_notify_email, ALLOWED_NODE_TEMPLATES
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.auth import get_current_user
from app.db.database import get_db
from app.db.models import User, Node, NodeMember, NodeJoinRequest, Credit, Result, Task
from app.services.campaigns import on_user_join_node, on_user_leave_node
from app.schemas.node import (
    NodeUpdate,
    NodeCreate,
    NodePublic,
    NodeDetail,
    NodeMemberOut,
    JoinRequestOut,
    TransferLeadership,
    NodeNotifyIn, 
    NodeNotifyOut
)
_last_bulk_notify: dict[int, datetime] = {}
router = APIRouter()


def _generate_invite_code(length: int = 8) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


async def _get_user_node(db: AsyncSession, user_id: int) -> NodeMember | None:
    result = await db.execute(
        select(NodeMember)
        .where(NodeMember.user_id == user_id)
        .options(selectinload(NodeMember.node))
    )
    return result.scalar_one_or_none()


@router.post("", response_model=NodeDetail, status_code=status.HTTP_201_CREATED)
async def create_node(
    payload: NodeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Un usuario solo puede estar en un nodo
    existing = await _get_user_node(db, current_user.id)
    if existing:
        raise HTTPException(status_code=400, detail="Ya perteneces a un nodo. Debes salir primero.")

    # Generar código único
    for _ in range(10):
        code = _generate_invite_code()
        check = await db.execute(select(Node).where(Node.invite_code == code))
        if not check.scalar_one_or_none():
            break
    else:
        raise HTTPException(status_code=500, detail="No se pudo generar código único")

    node = Node(
        name=payload.name.strip(),
        invite_code=code,
        created_by=current_user.id,
        member_count=1,
        is_public=True,
    )
    db.add(node)
    await db.flush()

    member = NodeMember(
        node_id=node.id,
        user_id=current_user.id,
        role="admin",
    )
    db.add(member)
    await db.commit()
    await db.refresh(node)

    return NodeDetail(
        id=node.id,
        name=node.name,
        logo_url=node.logo_url,
        logo_frame=getattr(node, 'logo_frame', None),
        unlocked_frames=getattr(node, 'unlocked_frames', None),
        member_count=node.member_count,
        is_public=node.is_public,
        invite_code=node.invite_code,
        created_at=node.created_at,
        my_role="admin",
        description=getattr(node, "description", None),
    )


@router.get("/me", response_model=NodeDetail)
async def get_my_node(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership:
        raise HTTPException(status_code=404, detail="No perteneces a ningún nodo")

    node = membership.node
    return NodeDetail(
        id=node.id,
        name=node.name,
        logo_url=node.logo_url,
        logo_frame=getattr(node, 'logo_frame', None),
        unlocked_frames=getattr(node, 'unlocked_frames', None),
        member_count=node.member_count,
        is_public=node.is_public,
        invite_code=node.invite_code if membership.role == "admin" else "",  # solo admin ve el código
        created_at=node.created_at,
        my_role=membership.role,
        description=getattr(node, "description", None),
    )


@router.get("", response_model=list[NodePublic])
async def list_public_nodes(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Listado parcial: nombre + member_count + logo (sin código ni miembros)."""
    result = await db.execute(
        select(Node).where(Node.is_public == True).order_by(Node.member_count.desc())
    )
    nodes = result.scalars().all()
    return nodes



@router.get("/ranking", response_model=list[NodePublic])
async def public_ranking(
    limit: int = 5,
    db: AsyncSession = Depends(get_db),
):
    """Ranking público de nodos (sin autenticación). Solo nombre, miembros y logo."""
    if limit < 1:
        limit = 1
    if limit > 20:
        limit = 20
    result = await db.execute(
        select(Node)
        .where(Node.is_public == True)
        .order_by(Node.member_count.desc(), Node.created_at.asc())
        .limit(limit)
    )
    return result.scalars().all()

@router.post("/join/{code}", response_model=NodeDetail)
async def join_by_code(
    code: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    existing = await _get_user_node(db, current_user.id)
    if existing:
        raise HTTPException(status_code=400, detail="Ya perteneces a un nodo")

    result = await db.execute(select(Node).where(Node.invite_code == code.upper()))
    node = result.scalar_one_or_none()
    if not node:
        raise HTTPException(status_code=404, detail="Código de invitación inválido")

    member = NodeMember(node_id=node.id, user_id=current_user.id, role="member")
    node.member_count += 1
    db.add(member)
    await on_user_join_node(db, current_user.id, node.id)
    await db.commit()
    await db.refresh(node)

    return NodeDetail(
        id=node.id,
        name=node.name,
        logo_url=node.logo_url,
        logo_frame=getattr(node, 'logo_frame', None),
        unlocked_frames=getattr(node, 'unlocked_frames', None),
        member_count=node.member_count,
        is_public=node.is_public,
        invite_code="",
        created_at=node.created_at,
        my_role="member",
        description=getattr(node, "description", None),
    )


@router.post("/{node_id}/request", status_code=status.HTTP_201_CREATED)
async def request_join(
    node_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    existing = await _get_user_node(db, current_user.id)
    if existing:
        raise HTTPException(status_code=400, detail="Ya perteneces a un nodo")

    result = await db.execute(select(Node).where(Node.id == node_id))
    node = result.scalar_one_or_none()
    if not node or not node.is_public:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    # Evitar solicitudes duplicadas
    check = await db.execute(
        select(NodeJoinRequest).where(
            NodeJoinRequest.node_id == node_id,
            NodeJoinRequest.user_id == current_user.id,
            NodeJoinRequest.status == "pending",
        )
    )
    if check.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Ya tienes una solicitud pendiente")

    req = NodeJoinRequest(node_id=node_id, user_id=current_user.id)
    db.add(req)
    await db.commit()
    return {"detail": "Solicitud enviada"}


@router.get("/{node_id}/requests", response_model=list[JoinRequestOut])
async def list_join_requests(
    node_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede ver las solicitudes")

    result = await db.execute(
        select(NodeJoinRequest)
        .where(NodeJoinRequest.node_id == node_id, NodeJoinRequest.status == "pending")
        .options(selectinload(NodeJoinRequest.user))
    )
    requests = result.scalars().all()
    return [
        JoinRequestOut(
            id=r.id,
            user_id=r.user_id,
            username=r.user.username,
            status=r.status,
            created_at=r.created_at,
        )
        for r in requests
    ]


@router.post("/{node_id}/requests/{request_id}/accept")
async def accept_request(
    node_id: int,
    request_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede aceptar")

    result = await db.execute(
        select(NodeJoinRequest).where(
            NodeJoinRequest.id == request_id,
            NodeJoinRequest.node_id == node_id,
            NodeJoinRequest.status == "pending",
        )
    )
    req = result.scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=404, detail="Solicitud no encontrada")

    # Comprobar que el usuario no se haya unido a otro nodo mientras tanto
    other = await _get_user_node(db, req.user_id)
    if other:
        req.status = "rejected"
        await db.commit()
        raise HTTPException(status_code=400, detail="El usuario ya pertenece a otro nodo")

    req.status = "accepted"
    member = NodeMember(node_id=node_id, user_id=req.user_id, role="member")
    node_result = await db.execute(select(Node).where(Node.id == node_id))
    node = node_result.scalar_one()
    node.member_count += 1
    db.add(member)
    await on_user_join_node(db, req.user_id, node_id)
    await db.commit()
    return {"detail": "Solicitud aceptada"}


@router.post("/{node_id}/requests/{request_id}/reject")
async def reject_request(
    node_id: int,
    request_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede rechazar")

    result = await db.execute(
        select(NodeJoinRequest).where(
            NodeJoinRequest.id == request_id,
            NodeJoinRequest.node_id == node_id,
            NodeJoinRequest.status == "pending",
        )
    )
    req = result.scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=404, detail="Solicitud no encontrada")

    req.status = "rejected"
    await db.commit()
    return {"detail": "Solicitud rechazada"}


@router.post("/leave")
async def leave_node(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership:
        raise HTTPException(status_code=404, detail="No perteneces a ningún nodo")

    node = membership.node
    node_id = node.id

    # Contar miembros
    count_result = await db.execute(
        select(func.count()).select_from(NodeMember).where(NodeMember.node_id == node_id)
    )
    total = count_result.scalar_one()

    if total <= 1:
        # Último miembro → eliminar el nodo completo
        await db.delete(node)
        await db.commit()
        return {"detail": "Has salido y el nodo ha sido eliminado (eras el último miembro)"}

    if membership.role == "admin":
        raise HTTPException(
            status_code=400,
            detail="Eres el admin. Transfiere el liderazgo antes de salir.",
        )

    node.member_count = max(0, node.member_count - 1)
    # Transferir aportación de nodo → progreso personal (campañas en marcha)
    await on_user_leave_node(db, current_user.id, node_id)
    await db.delete(membership)
    await db.commit()
    return {"detail": "Has salido del nodo"}

@router.post("/{node_id}/transfer")
async def transfer_leadership(
    node_id: int,
    payload: TransferLeadership,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede transferir el liderazgo")

    result = await db.execute(
        select(NodeMember).where(
            NodeMember.node_id == node_id,
            NodeMember.user_id == payload.new_admin_user_id,
        )
    )
    new_admin = result.scalar_one_or_none()
    if not new_admin:
        raise HTTPException(status_code=404, detail="El usuario no es miembro del nodo")

    membership.role = "member"
    new_admin.role = "admin"
    await db.commit()
    return {"detail": "Liderazgo transferido"}


@router.delete("/{node_id}/members/{user_id}")
async def kick_member(
    node_id: int,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede expulsar miembros")

    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="No puedes expulsarte a ti mismo")

    result = await db.execute(
        select(NodeMember).where(
            NodeMember.node_id == node_id,
            NodeMember.user_id == user_id,
        )
    )
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="Miembro no encontrado")

    node = membership.node
    node.member_count = max(0, node.member_count - 1)
    await on_user_leave_node(db, user_id, node_id)
    await db.delete(target)
    await db.commit()
    return {"detail": "Miembro expulsado"}

@router.post("/me/claim-admin")
async def claim_admin(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership:
        raise HTTPException(status_code=404, detail="No perteneces a ningún nodo")

    count_result = await db.execute(
        select(func.count()).select_from(NodeMember).where(NodeMember.node_id == membership.node_id)
    )
    total = count_result.scalar_one()

    if total != 1:
        raise HTTPException(status_code=400, detail="Solo puedes reclamar admin si eres el único miembro")

    membership.role = "admin"
    await db.commit()
    return {"detail": "Ahora eres administrador del nodo"}


# ========== Subida de logo ==========

from pathlib import Path
from fastapi import File, UploadFile
from fastapi.responses import FileResponse
import uuid
import shutil

UPLOAD_DIR = Path("uploads/nodes")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_SIZE = 1 * 1024 * 1024  # 1 MB
ALLOWED_CONTENT_TYPES = {"image/png"}



# ========== Subida de logo ==========

from pathlib import Path
from fastapi import File, UploadFile
from fastapi.responses import FileResponse

UPLOAD_DIR = Path("uploads/nodes")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_SIZE = 2 * 1024 * 1024  # 2 MB
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg"}
ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/jpg"}


@router.post("/{node_id}/logo")
async def upload_logo(
    node_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede subir el logo")

    filename = (file.filename or "logo.png").lower()
    ext = Path(filename).suffix
    if ext not in ALLOWED_EXTENSIONS and (file.content_type or "") not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail="Solo se permiten imágenes PNG o JPEG")

    content = await file.read()
    if len(content) > MAX_SIZE:
        raise HTTPException(status_code=400, detail="El archivo no puede superar 2 MB")
    if len(content) < 100:
        raise HTTPException(status_code=400, detail="Archivo vacío o inválido")

    # Guardar siempre como logo.png o logo.jpg según extensión
    save_ext = ext if ext in ALLOWED_EXTENSIONS else ".png"
    if save_ext == ".jpeg":
        save_ext = ".jpg"

    node_dir = UPLOAD_DIR / str(node_id)
    node_dir.mkdir(parents=True, exist_ok=True)
    filepath = node_dir / f"logo{save_ext}"

    # Borrar logos anteriores
    for old in node_dir.glob("logo.*"):
        old.unlink(missing_ok=True)

    with open(filepath, "wb") as f:
        f.write(content)

    result = await db.execute(select(Node).where(Node.id == node_id))
    node = result.scalar_one()
    node.logo_url = f"/uploads/nodes/{node_id}/logo{save_ext}"
    await db.commit()

    return {"logo_url": node.logo_url, "detail": "Logo actualizado"}


@router.get("/uploads/nodes/{node_id}/{filename}")
async def get_logo(node_id: int, filename: str):
    filepath = UPLOAD_DIR / str(node_id) / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Logo no encontrado")
    media = "image/png" if filename.endswith(".png") else "image/jpeg"
    return FileResponse(filepath, media_type=media)


@router.delete("/{node_id}")
async def delete_node(
    node_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Elimina el nodo completo (solo admin)."""
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede eliminar el nodo")

    result = await db.execute(select(Node).where(Node.id == node_id))
    node = result.scalar_one_or_none()
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    await db.delete(node)
    await db.commit()
    return {"detail": "Nodo eliminado"}




@router.get("/{node_id}/members", response_model=list[NodeMemberOut])
async def list_members(
    node_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id:
        raise HTTPException(status_code=403, detail="No perteneces a este nodo")

    is_admin = membership.role == "admin"

    result = await db.execute(
        select(NodeMember, User)
        .join(User, User.id == NodeMember.user_id)
        .where(NodeMember.node_id == node_id)
        .order_by(NodeMember.joined_at.asc())
    )
    rows = result.all()

    # Última actividad: max(crédito, resultado) por usuario
    last_active: dict[int, datetime] = {}
    if is_admin and rows:
        user_ids = [u.id for _, u in rows]

        cred = await db.execute(
            select(Credit.user_id, func.max(Credit.granted_at))
            .where(Credit.user_id.in_(user_ids))
            .group_by(Credit.user_id)
        )
        for uid, ts in cred.all():
            if ts:
                last_active[uid] = ts

        res = await db.execute(
            select(Task.user_id, func.max(Result.created_at))
            .join(Result, Result.task_id == Task.id)
            .where(Task.user_id.in_(user_ids))
            .group_by(Task.user_id)
        )
        # Si Result no tiene created_at, usa el campo de tiempo que tengáis
        for uid, ts in res.all():
            if not ts:
                continue
            prev = last_active.get(uid)
            if prev is None or ts > prev:
                last_active[uid] = ts

    out: list[NodeMemberOut] = []
    for mem, user in rows:
        out.append(
            NodeMemberOut(
                user_id=user.id,
                username=user.username,
                role=mem.role,
                joined_at=mem.joined_at,
                last_active_at=last_active.get(user.id) if is_admin else None,
            )
        )
    return out

@router.patch("/{node_id}", response_model=NodeDetail)
async def update_node(
    node_id: int,
    payload: NodeUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Renombrar nodo (solo admin)."""
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede editar el nodo")

    result = await db.execute(select(Node).where(Node.id == node_id))
    node = result.scalar_one_or_none()
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    if payload.name is not None:
        node.name = payload.name.strip()

    if payload.logo_frame is not None:
        frame = (payload.logo_frame or "").strip()
        if frame and frame != "none":
            frames = []
            if node.unlocked_frames:
                try:
                    frames = json.loads(node.unlocked_frames)
                except Exception:
                    frames = []
            if not isinstance(frames, list):
                frames = []
            if frame not in frames:
                raise HTTPException(
                    status_code=400,
                    detail="Marco no desbloqueado para este nodo",
                )
            node.logo_frame = frame
        else:
            node.logo_frame = None

    if payload.description is not None:
        text = (payload.description or "").strip()
        if len(text) > 500:
            raise HTTPException(status_code=400, detail="Descripción demasiado larga (máx. 500)")
        node.description = text or None

    await db.commit()
    await db.refresh(node)

    return NodeDetail(
        id=node.id,
        name=node.name,
        logo_url=node.logo_url,
        logo_frame=getattr(node, 'logo_frame', None),
        unlocked_frames=getattr(node, 'unlocked_frames', None),
        member_count=node.member_count,
        is_public=node.is_public,
        invite_code=node.invite_code if membership.role == "admin" else "",
        created_at=node.created_at,
        my_role=membership.role,
        description=getattr(node, "description", None),
    )

@router.post("/{node_id}/notify", response_model=NodeNotifyOut)
async def notify_members(
    node_id: int,
    payload: NodeNotifyIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    membership = await _get_user_node(db, current_user.id)
    if not membership or membership.node_id != node_id or membership.role != "admin":
        raise HTTPException(status_code=403, detail="Solo el admin puede notificar")

    if payload.template not in ALLOWED_NODE_TEMPLATES:
        raise HTTPException(status_code=400, detail="Plantilla no válida")

    is_bulk = not payload.user_ids
    if is_bulk:
        now = datetime.now(timezone.utc)
        last = _last_bulk_notify.get(node_id)
        if last and now - last < timedelta(hours=1):
            raise HTTPException(
                status_code=429,
                detail="Solo un envío masivo por nodo cada hora",
            )

    result = await db.execute(
        select(NodeMember, User)
        .join(User, User.id == NodeMember.user_id)
        .where(NodeMember.node_id == node_id)
    )
    rows = result.all()
    node = membership.node

    targets = []
    id_set = set(payload.user_ids or [])
    for mem, user in rows:
        if payload.user_ids is not None and user.id not in id_set:
            continue
        targets.append(user)

    if payload.user_ids is not None and len(targets) != len(id_set):
        raise HTTPException(status_code=400, detail="Algún user_id no pertenece al nodo")

    sent = failed = 0
    for user in targets:
        try:
            send_node_notify_email(
                to_email=user.email,
                username=user.username,
                node_name=node.name,
                template=payload.template,
                lang=getattr(user, "preferred_language", None) or "es",
            )
            sent += 1
        except Exception:
            failed += 1

    if is_bulk and sent:
        _last_bulk_notify[node_id] = datetime.now(timezone.utc)

    return NodeNotifyOut(sent=sent, failed=failed, template=payload.template)
