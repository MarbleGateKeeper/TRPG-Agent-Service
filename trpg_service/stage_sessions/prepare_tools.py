from dataclasses import dataclass

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact


@dataclass
class PrepareStageTools:
    engine: Engine

    def tool_handlers(self) -> dict:
        return {
            "select_scenario_bundle": self.select_scenario_bundle,
        }

    def select_scenario_bundle(self, request: dict, workspace: dict) -> dict:
        artifact_id = request.get("artifactId")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            return {
                "ok": False,
                "reason": "missing_artifact_id",
            }
        artifact_id = artifact_id.strip()
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if not artifact_satisfies_bundle_contract(artifact, SCENARIO_TO_PREPARE):
                return {
                    "ok": False,
                    "reason": "invalid_scenario_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "bundleStatus": artifact.bundle_status,
                }
            source_scenario = {
                "artifactId": artifact.id,
                "scenarioId": self._scenario_id_from_manifest(artifact.bundle_manifest),
                "path": artifact.path,
            }
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        prepare_workspace["sourceScenario"] = source_scenario
        return {
            "ok": True,
            "sourceScenario": source_scenario,
        }

    def _scenario_id_from_manifest(self, manifest: dict | None) -> str | None:
        if not isinstance(manifest, dict):
            return None
        scenario_id = manifest.get("scenarioId")
        return scenario_id if isinstance(scenario_id, str) else None
