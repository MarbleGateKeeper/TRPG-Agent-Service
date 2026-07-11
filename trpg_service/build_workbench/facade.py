from copy import deepcopy
from dataclasses import dataclass

from trpg_service.build_workbench.lifecycle import (
    WorkbenchPermissions,
    workbench_permissions,
)
from trpg_service.build_workbench.workspace_view import workbench_session

TERMINAL_WORKBENCH_STATUSES = {"sealed", "archived", "expired"}


@dataclass
class WorkbenchContext:
    stage_session_id: str
    owner_user_id: str
    group_id: str | None
    workspace: dict
    stage_session_status: str | None
    token: str | None = None


class WorkbenchServiceError(ValueError):
    def __init__(self, reason: str, *, status_code: int = 400, payload=None):
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code
        self.payload = payload


def require_active_writable(context: WorkbenchContext) -> None:
    stage_status = _normalized_status(context.stage_session_status)
    if stage_status != "active":
        raise ValueError("workbench_not_active")
    permissions = lifecycle_permissions(context)
    if not permissions.can_write:
        raise ValueError(permissions.expired_reason or "workbench_not_active")


def require_readable(context: WorkbenchContext) -> None:
    stage_status = _normalized_status(context.stage_session_status)
    if stage_status in {"archived", "expired"}:
        raise ValueError(f"workbench_{stage_status}")
    permissions = lifecycle_permissions(context)
    if not permissions.can_read:
        raise ValueError(permissions.expired_reason or "workbench_unavailable")


def lifecycle_permissions(context: WorkbenchContext) -> WorkbenchPermissions:
    return workbench_permissions(workbench_session(context.workspace))


def session_status(context: WorkbenchContext) -> str | None:
    statuses = _context_statuses(context)
    for status in statuses:
        if status in TERMINAL_WORKBENCH_STATUSES:
            return status
    for status in statuses:
        if status != "active":
            return status
    return statuses[-1] if statuses else None


def session_payload(context: WorkbenchContext) -> dict:
    session_data = workbench_session(context.workspace)
    payload = {
        "stageSessionId": context.stage_session_id,
        "ownerUserId": context.owner_user_id,
        "groupId": context.group_id,
        "status": session_status(context),
    }
    for source_key, target_key in (
        ("artifactRetentionExpiresAt", "artifactRetentionExpiresAt"),
        ("materialRetentionExpiresAt", "materialRetentionExpiresAt"),
        ("activeIdleExpiresAt", "activeIdleExpiresAt"),
        ("pendingLaunchIntent", "pendingLaunchIntent"),
        ("sealedArtifactIds", "sealedArtifactIds"),
        ("sealedAt", "sealedAt"),
        ("archivedAt", "archivedAt"),
        ("expiredAt", "expiredAt"),
        ("lastActivityAt", "lastActivityAt"),
    ):
        if source_key in session_data:
            payload[target_key] = deepcopy(session_data[source_key])
    return payload


def sealed_artifact_ids(result: dict) -> list[str]:
    artifact_ids: list[str] = []
    for key in ("scenarioBundle", "backgroundPackage", "rulePackage"):
        bundle = result.get(key)
        if isinstance(bundle, dict):
            artifact_id = _text(bundle.get("artifactId"))
            if artifact_id is not None:
                artifact_ids.append(artifact_id)
    artifact_id = _text(result.get("artifactId"))
    if artifact_id is not None:
        artifact_ids.append(artifact_id)
    return list(dict.fromkeys(artifact_ids))


def service_error(result: dict) -> WorkbenchServiceError:
    reason = result.get("reason")
    status_code = (
        404
        if reason
        in {
            "review_block_not_found",
            "patch_proposal_not_found",
            "base_draft_not_found",
            "current_draft_not_found",
        }
        else 410
        if reason == "anchor_orphaned"
        else 409
        if reason in {"material_in_use", "source_changed"}
        else 400
    )
    return WorkbenchServiceError(
        reason if isinstance(reason, str) else "",
        status_code=status_code,
        payload=result,
    )


def _context_statuses(context: WorkbenchContext) -> list[str]:
    return [
        status
        for status in (
            _normalized_status(context.stage_session_status),
            _normalized_status(workbench_session(context.workspace).get("status")),
        )
        if status is not None
    ]


def _normalized_status(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().casefold()
    return value or None


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
