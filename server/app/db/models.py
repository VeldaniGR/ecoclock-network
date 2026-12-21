"""Modelos de la base de datos: User, Task, Result, Credit."""
import json
from datetime import datetime, timezone
from sqlalchemy import (
    Column, DateTime, Float, ForeignKey, Integer, String, Text,
    Boolean, UniqueConstraint
)
from sqlalchemy import event
from sqlalchemy.orm import relationship
from app.db.database import Base

def utcnow():
    return datetime.now(timezone.utc)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    username = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    preferred_language = Column(String(10), nullable=True, default="es")
    created_at = Column(DateTime, default=utcnow)
    is_superadmin = Column(Boolean, nullable=False, default=False, server_default="false")
    # Rol en el panel /admin: None (sin acceso) o "collaborator"
    admin_role = Column(String(20), nullable=True)
    tasks = relationship("Task", back_populates="user")
    credits = relationship("Credit", back_populates="user")

class Task(Base):
    __tablename__ = "tasks"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String, default="pending")
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    assigned_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    user = relationship("User", back_populates="tasks")
    results = relationship("Result", back_populates="task")
    credits = relationship("Credit", back_populates="task")
    theme = Column(String(40), nullable=True, index=True)
    # Verificación por confirmaciones múltiples
    task_type = Column(String(40), nullable=True, index=True)  # biodiversity | ndvi | posidonia...
    required_confirmations = Column(Integer, nullable=False, default=3, server_default="3")
    verification_status = Column(
        String(12), nullable=False, default="open", server_default="open", index=True
    )  # open | verified | disputed
    verified_at = Column(DateTime, nullable=True)
    assignments = relationship("TaskAssignment", back_populates="task")


@event.listens_for(Task, "before_insert")
def _fill_task_type(mapper, connection, target):
    """Rellena task_type desde el payload para que los seeds no tengan que tocarse."""
    if target.task_type:
        return
    try:
        raw = target.payload
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        t = str(data.get("type") or "").lower()
        target.task_type = t or None
    except Exception:
        pass


class TaskAssignment(Base):
    """Asignación de una tarea a un usuario (una por usuario y tarea)."""
    __tablename__ = "task_assignments"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    assigned_at = Column(DateTime, nullable=False, default=utcnow)
    submitted_at = Column(DateTime, nullable=True)

    task = relationship("Task", back_populates="assignments")

    __table_args__ = (
        UniqueConstraint("task_id", "user_id", name="uq_task_assignment_task_user"),
    )


class Result(Base):
    __tablename__ = "results"
    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False, index=True)
    output = Column(Text, nullable=False)
    compute_time_sec = Column(Float, nullable=True)
    client = Column(String, nullable=True)        # flutter_mobile | gui | cli
    client_mode = Column(String, nullable=True)   # manual | auto
    created_at = Column(DateTime, default=utcnow)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    is_real = Column(Boolean, nullable=False, default=False, server_default="false")
    agrees = Column(Boolean, nullable=True)  # None = sin evaluar; True/False tras el consenso
    task = relationship("Task", back_populates="results")

class Credit(Base):
    __tablename__ = "credits"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id"), nullable=False, index=True)
    amount = Column(Float, nullable=False, default=1.0)
    granted_at = Column(DateTime, default=utcnow, nullable=False)
    state = Column(
        String(12), nullable=False, default="provisional", server_default="provisional", index=True
    )  # provisional | consolidated
    consolidated_at = Column(DateTime, nullable=True)
    user = relationship("User", back_populates="credits")
    task = relationship("Task", back_populates="credits")

class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String, nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)

class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String, nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    revoked_at = Column(DateTime, nullable=True)

    user = relationship("User", backref="refresh_tokens")

# === Nodos Ciudadanos ===

from sqlalchemy import Boolean  # si no está ya importado arriba

class Node(Base):
    __tablename__ = "nodes"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(80), nullable=False)
    invite_code = Column(String(12), unique=True, index=True, nullable=False)
    logo_url = Column(String, nullable=True)
    logo_frame = Column(String(40), nullable=True)
    unlocked_frames = Column(Text, nullable=True)  # JSON list
    description = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=utcnow)
    member_count = Column(Integer, default=1, nullable=False)
    is_public = Column(Boolean, default=True, nullable=False)

    members = relationship("NodeMember", back_populates="node", cascade="all, delete-orphan")
    join_requests = relationship("NodeJoinRequest", back_populates="node", cascade="all, delete-orphan")
    creator = relationship("User", foreign_keys=[created_by])


class NodeMember(Base):
    __tablename__ = "node_members"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(Integer, ForeignKey("nodes.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role = Column(String(20), nullable=False, default="member")  # "admin" | "member"
    joined_at = Column(DateTime, default=utcnow)

    node = relationship("Node", back_populates="members")
    user = relationship("User")


class NodeJoinRequest(Base):
    __tablename__ = "node_join_requests"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(Integer, ForeignKey("nodes.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="pending")  # pending | accepted | rejected
    created_at = Column(DateTime, default=utcnow)

    node = relationship("Node", back_populates="join_requests")
    user = relationship("User")


class Expedition(Base):
    """Expedición mensual / meta colectiva de la red."""
    __tablename__ = "expeditions"

    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String(40), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    task_type = Column(String(40), nullable=True)  # biodiversity | None = todas
    goal_value = Column(Integer, nullable=False)
    current_value = Column(Integer, nullable=False, default=0)
    reward_frame = Column(String(40), nullable=True)
    reward_badge_id = Column(String(40), nullable=True)
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    theme = Column(String(40), nullable=True)       # temática de las tareas (arctic, fungi...)
    tile_slug = Column(String(40), nullable=True)   # loseta del mapa de impacto

class ImpactTile(Base):
    """Loseta geográfica del mapa de impacto (Ártico, Mediterráneo, etc.)."""
    __tablename__ = "impact_tiles"

    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String(40), unique=True, nullable=False, index=True)  # "arctic", "mediterranean"...
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    # Opcional: bbox o metadatos de la proyección para asignación por coordenadas
    # min_lat = Column(Float, nullable=True)
    # max_lat = Column(Float, nullable=True)
    # min_lon = Column(Float, nullable=True)
    # max_lon = Column(Float, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class UserImpactHex(Base):
    """Hexágono desbloqueado por un usuario dentro de una loseta."""
    __tablename__ = "user_impact_hexes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    tile_slug = Column(String(40), nullable=False, index=True)      # "arctic"
    hex_code = Column(String(10), nullable=False)                   # "D7", "E5"...
    color = Column(String(20), nullable=False)                      # "glacier", "gold"...
    source = Column(String(40), nullable=False)                     # "expedition_claim" | "photo_validated" | "task_geo"
    expedition_slug = Column(String(40), nullable=True, index=True)
    # Coordenadas de origen (cuando la asignación sea inteligente por tarea real)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    unlocked_at = Column(DateTime, default=utcnow, nullable=False)
    validated_at = Column(DateTime, nullable=True)                  # cuando se valida la foto exterior
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint("user_id", "tile_slug", "hex_code", name="uq_user_tile_hex"),
    )


class NavigatorEnvelope(Base):
    """Sobre de navegante (actividad exterior) por usuario + expedición."""
    __tablename__ = "navigator_envelopes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    expedition_slug = Column(String(40), nullable=False, index=True)
    tile_slug = Column(String(40), nullable=False, default="arctic")
    # ready | sent | validated  (locked no se persiste)
    status = Column(String(20), nullable=False, default="ready")
    trigger = Column(String(20), nullable=True)  # hexes | tasks
    hex_count_at_ready = Column(Integer, nullable=True)
    task_count_at_ready = Column(Integer, nullable=True)
    ready_at = Column(DateTime, default=utcnow, nullable=False)
    sent_at = Column(DateTime, nullable=True)
    validated_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "expedition_slug", name="uq_user_expedition_envelope"
        ),
    )

class ContactThread(Base):
    """Conversación del buzón de contacto (un hilo por remitente y asunto)."""
    __tablename__ = "contact_threads"

    id = Column(Integer, primary_key=True, index=True)
    subject = Column(String(300), nullable=False)
    contact_email = Column(String(320), nullable=False, index=True)
    contact_name = Column(String(200), nullable=True)
    status = Column(String(12), nullable=False, default="open", server_default="open", index=True)
    is_read = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_message_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(Integer, primary_key=True, index=True)
    thread_id = Column(Integer, ForeignKey("contact_threads.id"), nullable=False, index=True)
    direction = Column(String(8), nullable=False)  # in | out | note
    resend_email_id = Column(String(64), nullable=True, unique=True, index=True)
    message_id = Column(String(500), nullable=True, index=True)
    in_reply_to = Column(String(500), nullable=True)
    from_addr = Column(String(320), nullable=False)
    to_addr = Column(String(320), nullable=True)
    subject = Column(String(300), nullable=True)
    body_text = Column(Text, nullable=True)
    auth_summary = Column(String(80), nullable=True)
    sent_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

class ExpeditionParticipant(Base):
    """Usuario que participa en una campaña (para repartir y medir la participación)."""
    __tablename__ = "expedition_participants"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    expedition_id = Column(Integer, ForeignKey("expeditions.id"), nullable=False, index=True)
    joined_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "expedition_id", name="uq_user_expedition_participant"),
    )

class ExpeditionScopeProgress(Base):
    """Progreso de campaña por ámbito: nodo (compartido) o usuario sin nodo (personal)."""
    __tablename__ = "expedition_scope_progress"

    id = Column(Integer, primary_key=True, index=True)
    expedition_id = Column(Integer, ForeignKey("expeditions.id"), nullable=False, index=True)
    # Exactamente uno de los dos (nodo XOR usuario personal):
    node_id = Column(Integer, ForeignKey("nodes.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    current_value = Column(Integer, nullable=False, default=0)
    completed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        # Unicidad por ámbito (índices parciales en la migración)
    )


class ExpeditionContribution(Base):
    """Aportación de un usuario a una campaña (en un nodo o en modo personal).

    Sirve para, al salir del nodo, transferir su aportación al progreso personal
    sin restar del contador del nodo.
    """
    __tablename__ = "expedition_contributions"

    id = Column(Integer, primary_key=True, index=True)
    expedition_id = Column(Integer, ForeignKey("expeditions.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    # null = aportación hecha sin nodo (personal)
    node_id = Column(Integer, ForeignKey("nodes.id"), nullable=True, index=True)
    amount = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "expedition_id", "user_id", "node_id",
            name="uq_exp_contrib_exp_user_node",
        ),
    )
