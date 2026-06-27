from datetime import datetime, timedelta, timezone

from trpg_service.build_workbench.lifecycle import (
    WorkbenchLifecyclePolicy,
    active_idle_expires_at,
    sealed_retention_expires_at,
    workbench_permissions,
)


NOW = datetime(2026, 6, 27, 12, 0, tzinfo=timezone.utc)


def test_active_idle_expiry_extends_from_last_activity():
    policy = WorkbenchLifecyclePolicy(active_ttl=timedelta(days=14))

    assert active_idle_expires_at(NOW, policy) == datetime(
        2026, 7, 11, 12, 0, tzinfo=timezone.utc
    )


def test_sealed_retention_expiry_extends_from_seal_time():
    policy = WorkbenchLifecyclePolicy(artifact_retention=timedelta(days=30))

    assert sealed_retention_expires_at(NOW, policy) == datetime(
        2026, 7, 27, 12, 0, tzinfo=timezone.utc
    )


def test_active_before_idle_expiry_is_writable():
    session_data = {
        "status": "active",
        "activeIdleExpiresAt": "2026-07-11T12:00:00+00:00",
    }

    permissions = workbench_permissions(session_data, now=NOW)

    assert permissions.status == "active"
    assert permissions.can_read is True
    assert permissions.can_write is True
    assert permissions.can_download is False
    assert permissions.expired_reason is None


def test_active_after_idle_expiry_is_expired():
    session_data = {
        "status": "active",
        "activeIdleExpiresAt": "2026-06-27T11:59:59+00:00",
    }

    permissions = workbench_permissions(session_data, now=NOW)

    assert permissions.status == "expired"
    assert permissions.can_read is False
    assert permissions.can_write is False
    assert permissions.can_download is False
    assert permissions.expired_reason == "active_idle_expired"


def test_sealed_before_retention_expiry_is_readable_downloadable_not_writable():
    session_data = {
        "status": "sealed",
        "artifactRetentionExpiresAt": "2026-07-27T12:00:00+00:00",
    }

    permissions = workbench_permissions(session_data, now=NOW)

    assert permissions.status == "sealed"
    assert permissions.can_read is True
    assert permissions.can_write is False
    assert permissions.can_download is True
    assert permissions.expired_reason is None


def test_sealed_after_retention_expiry_is_expired():
    session_data = {
        "status": "sealed",
        "artifactRetentionExpiresAt": "2026-06-27T11:59:59+00:00",
    }

    permissions = workbench_permissions(session_data, now=NOW)

    assert permissions.status == "expired"
    assert permissions.can_read is False
    assert permissions.can_write is False
    assert permissions.can_download is False
    assert permissions.expired_reason == "sealed_retention_expired"
