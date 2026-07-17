from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class Base(DeclarativeBase):
    pass


class ArtifactRecord(Base):
    __tablename__ = "artifacts"
    __table_args__ = (Index("ix_artifacts_kind_domain_type", "kind", "domain_type"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("art"))
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Relative POSIX path under the configured artifact root; memory:// sentinels
    # are allowed for in-memory test artifacts until the legacy test path is gone.
    path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    package_format_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    package_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    domain_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage_produced_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage_handoff_to: Mapped[str | None] = mapped_column(String(64), nullable=True)
    primary_member_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    manifest: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    owner_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage_session_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("stage_sessions.id"),
        nullable=True,
    )
    source: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TableRecord(Base):
    __tablename__ = "tables"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tbl"))
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    scenario_artifact_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=True,
    )
    session_artifact_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=True,
    )
    prepared_bundle_artifact_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="lobby")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunRecord(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("run"))
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tables.id"),
        nullable=False,
        index=True,
    )
    current_run_artifact_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_applied_turn_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    run_controls: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class StageSessionRecord(Base):
    __tablename__ = "stage_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("stg"))
    stage: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    workspace: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    __table_args__ = (
        Index(
            "uq_active_build_world_session_scope_group_owner",
            "scope",
            "group_id",
            "user_id",
            unique=True,
            sqlite_where=(stage == "build-world") & (status == "active"),
        ),
        Index(
            "ix_stage_sessions_stage_scope_group_user_status",
            "stage",
            "scope",
            "group_id",
            "user_id",
            "status",
        ),
    )


class BuildWorkbenchTokenRecord(Base):
    __tablename__ = "build_workbench_tokens"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("bwt"))
    stage_session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("stage_sessions.id"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    token_type: Mapped[str] = mapped_column(String(32), nullable=False, default="owner")
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    owner_user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StageSessionEventRecord(Base):
    __tablename__ = "stage_session_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("sev"))
    stage_session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("stage_sessions.id"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StageRouteBindingRecord(Base):
    __tablename__ = "stage_route_bindings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("srb"))
    route_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    stage: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    __table_args__ = (
        Index(
            "uq_active_group_stage_route",
            "route_type",
            "group_id",
            unique=True,
            sqlite_where=(route_type == "group") & (status == "active"),
        ),
        Index(
            "uq_active_private_stage_route",
            "route_type",
            "user_id",
            unique=True,
            sqlite_where=(route_type == "private") & (status == "active"),
        ),
    )


class OutboxRecord(Base):
    __tablename__ = "outbox"
    __table_args__ = (Index("ix_outbox_status_next_retry_at", "status", "next_retry_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("out"))
    delivery: Mapped[dict] = mapped_column(JSON, nullable=False)
    action: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    run_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("runs.id"),
        nullable=True,
        index=True,
    )
    turn_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    response: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class InboundQueueRecord(Base):
    __tablename__ = "inbound_queue"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("inq"))
    dedupe_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True, index=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False, default="napcat")
    scope: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    message_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    conversation_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    route_stage: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    route_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    processing_job_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("processing_jobs.id", deferrable=True, initially="DEFERRED"),
        nullable=True,
        index=True,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    raw: Mapped[dict] = mapped_column(JSON, nullable=False)
    attachments: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    runtime_message: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class ProcessingJobRecord(Base):
    __tablename__ = "processing_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("job"))
    conversation_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running", index=True)
    event_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class NapCatBindingRecord(Base):
    __tablename__ = "napcat_bindings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ncb"))
    adapter: Mapped[str] = mapped_column(String(32), nullable=False, default="napcat")
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tables.id"),
        nullable=False,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("runs.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class SeatBindingRecord(Base):
    __tablename__ = "seat_bindings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("seat"))
    platform: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tables.id"),
        nullable=False,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("runs.id"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    seat_key: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    __table_args__ = (
        Index(
            "uq_active_seat_binding",
            "platform",
            "table_id",
            "run_id",
            "user_id",
            unique=True,
            sqlite_where=(status == "active"),
        ),
        Index("ix_seat_bindings_platform_user_status", "platform", "user_id", "status"),
    )


class AccountRecord(Base):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("acct"))
    qq_user_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_create: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class WhitelistedGroupRecord(Base):
    __tablename__ = "group_whitelist"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wlg"))
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class WebSessionRecord(Base):
    __tablename__ = "web_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wse"))
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SeriesRecord(Base):
    __tablename__ = "series"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ser"))
    owner_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    publish_level: Mapped[str] = mapped_column(String(16), nullable=False, default="private")
    default_evolution_profile: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="full",
    )
    mainline_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class PublishGrantRecord(Base):
    __tablename__ = "publish_grants"
    __table_args__ = (
        Index(
            "uq_publish_grant",
            "subject_type",
            "subject_id",
            "grantee_type",
            "grantee_id",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pgr"))
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    grantee_type: Mapped[str] = mapped_column(String(16), nullable=False)
    grantee_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContentPackageRecord(Base):
    __tablename__ = "content_packages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cpk"))
    source_proposal_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
    owner_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    series_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("series.id"),
        nullable=True,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    overlay: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class ContentPackageVersionRecord(Base):
    __tablename__ = "content_package_versions"
    __table_args__ = (
        Index(
            "uq_content_package_version",
            "package_id",
            "version",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cpv"))
    package_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_packages.id"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=True,
    )
    migration_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    major_upgrade: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    preserve_previous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScenarioRecord(Base):
    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("scn2"))
    owner_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    series_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("series.id"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    publish_level: Mapped[str] = mapped_column(String(16), nullable=False, default="private")
    evolution_profile: Mapped[str] = mapped_column(String(16), nullable=False, default="card")
    share_code: Mapped[str] = mapped_column(String(6), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class ScenarioVersionRecord(Base):
    __tablename__ = "scenario_versions"
    __table_args__ = (
        Index(
            "uq_scenario_version",
            "scenario_id",
            "version",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("scv"))
    scenario_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("scenarios.id"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("artifacts.id"),
        nullable=True,
    )
    rule_stack: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    background_stack: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    min_players: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_players: Mapped[int | None] = mapped_column(Integer, nullable=True)
    migration_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    major_upgrade: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    preserve_previous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContentEntryRecord(Base):
    __tablename__ = "content_entries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cet"))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    payload_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    payload_json: Mapped[dict | list | int | float | bool | None] = mapped_column(
        JSON,
        nullable=True,
    )
    payload_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_blob: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class VersionContentEntryRecord(Base):
    __tablename__ = "version_content_entries"
    __table_args__ = (
        Index(
            "uq_version_document_key",
            "version_ref",
            "document",
            "document_key",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("vce"))
    version_ref: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    document: Mapped[str] = mapped_column(String(64), nullable=False)
    document_key: Mapped[str] = mapped_column(String(128), nullable=False)
    entry_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_entries.id"),
        nullable=False,
        index=True,
    )
    document_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    audience: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MemoryEntryRecord(Base):
    __tablename__ = "memory_entries"
    # AUTOINCREMENT:禁止 SQLite 复用已删除的最大 id——否则新行可能继承
    # 残留在 vec0 表里的孤儿向量(验收 8b M-B)。
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    series_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    table_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    seat_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    owner_account_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
    visibility_state: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    version_ref: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    entity_ref: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    artifact_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    member_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_ordinal: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CanonNodeRecord(Base):
    __tablename__ = "canon_nodes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cnn"))
    series_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("series.id"),
        nullable=False,
        index=True,
    )
    parent_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("canon_nodes.id"),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    state_delta: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    openable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_table_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_proposal_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
    anchored_stack: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    accumulated_overlays: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class AchievementDefinitionRecord(Base):
    __tablename__ = "achievement_definitions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ach"))
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    condition_text: Mapped[str] = mapped_column(Text, nullable=False)
    hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class CharacterCardRecord(Base):
    __tablename__ = "character_cards"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("card"))
    owner_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    series_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("series.id"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    sheet: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    rule_version_ref: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("content_package_versions.id"),
        nullable=True,
        index=True,
    )
    forked_from: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("character_cards.id"),
        nullable=True,
        index=True,
    )
    experience_chapters: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )


class PlayTableRecord(Base):
    __tablename__ = "play_tables"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tbl"))
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scenario_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("scenario_versions.id"),
        nullable=False,
        index=True,
    )
    canon_node_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("canon_nodes.id"),
        nullable=True,
        index=True,
    )
    host_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    reopened_as: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=True,
        index=True,
    )
    host_plays: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="preparing",
        index=True,
    )
    suspension_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hard_deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    halfway_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    final_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    decision_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    __table_args__ = (
        Index(
            "uq_active_play_table_per_group",
            "group_id",
            unique=True,
            sqlite_where=status == "active",
        ),
    )


class PlayTableRunRecord(Base):
    __tablename__ = "play_table_runs"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("ptr"),
    )
    play_table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tables.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("runs.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ScenarioRunValidationRecord(Base):
    __tablename__ = "scenario_run_validations"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("srv"),
    )
    scenario_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("scenario_versions.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    validated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CardNodeRecord(Base):
    __tablename__ = "card_nodes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cnd"))
    card_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("character_cards.id"),
        nullable=False,
        index=True,
    )
    parent_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("card_nodes.id"),
        nullable=True,
        index=True,
    )
    sheet: Mapped[dict] = mapped_column(JSON, nullable=False)
    rule_version_ref: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("content_package_versions.id"),
        nullable=True,
        index=True,
    )
    scenario_version_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("scenario_versions.id"),
        nullable=True,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_table_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=True,
        index=True,
    )
    experience: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        CheckConstraint(
            "kind IN ('created', 'settled', 'aborted', 'departed', 'died', 'major-fork')",
            name="ck_card_nodes_kind",
        ),
        Index(
            "uq_card_nodes_root_per_card",
            "card_id",
            unique=True,
            sqlite_where=parent_id.is_(None),
        ),
    )


class PlayTableSeatRecord(Base):
    __tablename__ = "play_table_seats"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pts"))
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    player_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    invite_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="invited",
    )
    reachable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    card_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("character_cards.id"),
        nullable=True,
        index=True,
    )
    source_node_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("card_nodes.id"),
        nullable=True,
        index=True,
    )
    working_sheet: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    working_rule_version_ref: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("content_package_versions.id"),
        nullable=True,
        index=True,
    )
    working_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    working_context_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )
    safety_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    departure_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    departure_narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    departed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    card_draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ready: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )
    __table_args__ = (
        Index(
            "uq_play_table_seat_player",
            "table_id",
            "player_account_id",
            unique=True,
        ),
    )


class PlayTableDepartureRecord(Base):
    __tablename__ = "play_table_departures"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("ptd"),
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    seat_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_table_seats.id"),
        nullable=False,
        index=True,
    )
    requested_by_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    request_reason: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        index=True,
    )
    options: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    selected_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selected_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'expired')",
            name="ck_play_table_departures_status",
        ),
        CheckConstraint(
            "selected_kind IS NULL OR selected_kind IN ('departed', 'died')",
            name="ck_play_table_departures_kind",
        ),
        Index(
            "uq_pending_departure_per_table",
            "table_id",
            unique=True,
            sqlite_where=status == "pending",
        ),
    )


class PlayTableSettlementDecisionRecord(Base):
    __tablename__ = "play_table_settlement_decisions"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("std"),
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    requested_by_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        index=True,
    )
    options: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    selected_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selected_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'expired')",
            name="ck_play_table_settlement_decisions_status",
        ),
        CheckConstraint(
            "selected_kind IS NULL OR selected_kind IN ('settled', 'aborted')",
            name="ck_play_table_settlement_decisions_kind",
        ),
        Index(
            "uq_pending_settlement_decision_per_table",
            "table_id",
            unique=True,
            sqlite_where=status == "pending",
        ),
    )


class PlayTableSettlementRecord(Base):
    __tablename__ = "play_table_settlements"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("stl"),
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        unique=True,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    seat_summaries: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    revealed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        CheckConstraint(
            "kind IN ('settled', 'aborted')",
            name="ck_play_table_settlements_kind",
        ),
    )


class AchievementAwardRecord(Base):
    __tablename__ = "achievement_awards"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("awd"),
    )
    definition_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("achievement_definitions.id"),
        nullable=False,
        index=True,
    )
    player_account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=False,
        index=True,
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    seat_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_table_seats.id"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    awarded_by_account_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=True,
        index=True,
    )
    awarded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    revoked_by_account_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=True,
        index=True,
    )
    __table_args__ = (
        CheckConstraint(
            "source IN ('ai', 'milestone', 'host')",
            name="ck_achievement_awards_source",
        ),
        Index(
            "uq_achievement_awards_definition_player_table",
            "definition_id",
            "player_account_id",
            "table_id",
            unique=True,
        ),
    )


class EvolutionProposalRecord(Base):
    __tablename__ = "evolution_proposals"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("evp"),
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    series_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("series.id"),
        nullable=False,
        index=True,
    )
    channel: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        index=True,
    )
    adopted_resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    adopted_resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_by_account_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("accounts.id"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    __table_args__ = (
        CheckConstraint(
            "channel IN ('overlay', 'world')",
            name="ck_evolution_proposals_channel",
        ),
        CheckConstraint(
            "status IN ('pending', 'adopted', 'downgraded', 'archived')",
            name="ck_evolution_proposals_status",
        ),
        Index(
            "uq_evolution_proposal_table_channel",
            "table_id",
            "channel",
            unique=True,
        ),
    )


class PlayTableAuditRecord(Base):
    __tablename__ = "play_table_audits"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_id("pta"),
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    seat_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("play_table_seats.id"),
        nullable=True,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CardAssistMessageRecord(Base):
    __tablename__ = "card_assist_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cam"))
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    seat_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_table_seats.id"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_card_assist_messages_role",
        ),
    )


class CardSnapshotRecord(Base):
    __tablename__ = "card_snapshots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("csnp"))
    card_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("character_cards.id"),
        nullable=False,
        index=True,
    )
    table_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("play_tables.id"),
        nullable=False,
        index=True,
    )
    sheet: Mapped[dict] = mapped_column(JSON, nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        Index(
            "uq_card_snapshot_card_table",
            "card_id",
            "table_id",
            unique=True,
        ),
    )
