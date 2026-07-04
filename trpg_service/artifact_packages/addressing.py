from __future__ import annotations

from trpg_service.artifact_packages.models import capability_member_id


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

def resolve_member_id(manifest_capabilities: dict, domain: str, key: str) -> str:
    return capability_member_id(manifest_capabilities, domain, key)


def prepared_session_member_id(manifest_capabilities: dict, key: str) -> str:
    domain, capability_key = PREPARED_SESSION_KEYS[key]
    return resolve_member_id(manifest_capabilities, domain, capability_key)


def run_state_member_id(manifest_capabilities: dict, key: str) -> str:
    domain, capability_key = RUN_STATE_KEYS[key]
    return resolve_member_id(manifest_capabilities, domain, capability_key)
