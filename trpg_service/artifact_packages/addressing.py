from __future__ import annotations

from trpg_service.artifact_packages.models import (
    ArtifactPackageError,
    capability_member_id,
)


PREPARED_SESSION_KEYS = {
    "session": ("preparedSession", "sessionMemberId"),
    "scenario": ("preparedSession", "scenarioMemberId"),
    "run_public": ("preparedSession", "runPublicMemberId"),
    "run_gm": ("preparedSession", "runGmMemberId"),
}

RUN_STATE_KEYS = {
    "public": ("runState", "publicMemberId"),
    "gm": ("runState", "gmMemberId"),
    "session_log": ("runState", "sessionLogMemberId"),
    "history_summary": ("runState", "historySummaryMemberId"),
}

# v1 shim fallback, removed in Phase 2c.
_V1_FALLBACK = {
    ("preparedSession", "sessionMemberId"): "session.public",
    ("preparedSession", "scenarioMemberId"): "scenario.carried",
    ("preparedSession", "runPublicMemberId"): "run.initial-public",
    ("preparedSession", "runGmMemberId"): "run.initial-gm",
    ("runState", "publicMemberId"): "run.current-public",
    ("runState", "gmMemberId"): "run.current-gm",
    ("runState", "sessionLogMemberId"): "session-log.public",
    ("runState", "historySummaryMemberId"): "run.history-summary",
}


def resolve_member_id(manifest_capabilities: dict, domain: str, key: str) -> str:
    try:
        return capability_member_id(manifest_capabilities, domain, key)
    except ArtifactPackageError:
        fallback = _V1_FALLBACK.get((domain, key))
        if fallback is not None:
            return fallback
        raise


def prepared_session_member_id(manifest_capabilities: dict, key: str) -> str:
    domain, capability_key = PREPARED_SESSION_KEYS[key]
    return resolve_member_id(manifest_capabilities, domain, capability_key)


def run_state_member_id(manifest_capabilities: dict, key: str) -> str:
    domain, capability_key = RUN_STATE_KEYS[key]
    return resolve_member_id(manifest_capabilities, domain, capability_key)
