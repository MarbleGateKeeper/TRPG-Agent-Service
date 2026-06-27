from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class WorkbenchLifecyclePolicy:
    active_ttl: timedelta = timedelta(days=14)
    artifact_retention: timedelta = timedelta(days=30)
    material_retention: timedelta = timedelta(days=30)


@dataclass(frozen=True)
class WorkbenchPermissions:
    status: str
    can_read: bool
    can_write: bool
    can_download: bool
    expired_reason: str | None = None


def aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso_utc(value: datetime) -> str:
    return aware_utc(value).isoformat()


def parse_iso_utc(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return aware_utc(parsed)


def active_idle_expires_at(
    last_activity_at: datetime,
    policy: WorkbenchLifecyclePolicy,
) -> datetime:
    return aware_utc(last_activity_at) + policy.active_ttl


def sealed_retention_expires_at(
    sealed_at: datetime,
    policy: WorkbenchLifecyclePolicy,
) -> datetime:
    return aware_utc(sealed_at) + policy.artifact_retention


def token_expires_at_for_session(
    session_data: dict,
    now: datetime | None = None,
) -> datetime:
    timestamp = aware_utc(now)
    status = _status(session_data)
    if status == "sealed":
        return parse_iso_utc(session_data.get("artifactRetentionExpiresAt")) or timestamp
    if status == "active":
        return parse_iso_utc(session_data.get("activeIdleExpiresAt")) or timestamp
    return timestamp


def workbench_permissions(
    session_data: dict,
    now: datetime | None = None,
) -> WorkbenchPermissions:
    timestamp = aware_utc(now)
    status = _status(session_data)
    if status == "sealed":
        retention_expires_at = parse_iso_utc(session_data.get("artifactRetentionExpiresAt"))
        if retention_expires_at is not None and retention_expires_at <= timestamp:
            return WorkbenchPermissions(
                status="expired",
                can_read=False,
                can_write=False,
                can_download=False,
                expired_reason="sealed_retention_expired",
            )
        return WorkbenchPermissions(
            status="sealed",
            can_read=True,
            can_write=False,
            can_download=True,
        )
    if status == "active":
        idle_expires_at = parse_iso_utc(session_data.get("activeIdleExpiresAt"))
        if idle_expires_at is not None and idle_expires_at <= timestamp:
            return WorkbenchPermissions(
                status="expired",
                can_read=False,
                can_write=False,
                can_download=False,
                expired_reason="active_idle_expired",
            )
        return WorkbenchPermissions(
            status="active",
            can_read=True,
            can_write=True,
            can_download=False,
        )
    if status in {"expired", "archived"}:
        return WorkbenchPermissions(
            status=status,
            can_read=False,
            can_write=False,
            can_download=False,
            expired_reason=f"workbench_{status}",
        )
    return WorkbenchPermissions(
        status=status or "unknown",
        can_read=False,
        can_write=False,
        can_download=False,
        expired_reason="workbench_unavailable",
    )


def _status(session_data: dict) -> str | None:
    value = session_data.get("status") if isinstance(session_data, dict) else None
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None
