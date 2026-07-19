from __future__ import annotations

import hashlib

from sqlalchemy import select

from trpg_service.storage.models import (
    ArtifactRecord,
    ContentPackageVersionRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    ScenarioVersionRecord,
)


class RuleStackBindingError(RuntimeError):
    pass


def row_native_rule_artifact_id(content_package_version_id: str) -> str:
    digest = hashlib.sha256(content_package_version_id.encode("utf-8")).hexdigest()
    return f"art_rule_{digest[:48]}"


def rule_artifact_ids_for_run(session, run_id: str) -> tuple[str, ...]:
    link = session.scalar(
        select(PlayTableRunRecord).where(PlayTableRunRecord.run_id == run_id)
    )
    if link is None:
        return ()
    table = session.get(PlayTableRecord, link.play_table_id)
    if table is None:
        raise RuleStackBindingError("play_table_missing")
    scenario_version = session.get(ScenarioVersionRecord, table.scenario_version_id)
    if scenario_version is None:
        raise RuleStackBindingError("scenario_version_missing")

    artifact_ids = []
    for version_id in scenario_version.rule_stack:
        version = session.get(ContentPackageVersionRecord, version_id)
        if version is None:
            raise RuleStackBindingError("rule_version_missing")
        artifact_id = version.artifact_id or row_native_rule_artifact_id(version.id)
        if session.get(ArtifactRecord, artifact_id) is None:
            raise RuleStackBindingError("rule_artifact_missing")
        artifact_ids.append(artifact_id)
    return tuple(artifact_ids)
