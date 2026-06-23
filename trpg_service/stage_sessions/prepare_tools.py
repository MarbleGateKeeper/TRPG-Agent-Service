from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.runners.prepare_lobby import PrepareLobbyError, load_scenario_bundle_lobby
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace


@dataclass
class PrepareStageTools:
    engine: Engine

    def tool_handlers(self) -> dict:
        return {
            "read_scenario_lobby": self.read_scenario_lobby,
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
            if not artifact_visible_to_workspace(artifact.source, workspace):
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
            "sourceScenario": _model_visible_source_scenario(source_scenario),
        }

    def read_scenario_lobby(self, request: dict, workspace: dict) -> dict:
        artifact_id = self._artifact_id_from_request_or_workspace(request, workspace)
        if artifact_id is None:
            return {"ok": False, "reason": "missing_source_scenario"}
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if not artifact_visible_to_workspace(artifact.source, workspace):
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
        if source_scenario["path"].startswith("memory://"):
            return {
                "ok": False,
                "reason": "unreadable_source_scenario",
                "artifactId": artifact_id,
            }
        try:
            bundle = load_scenario_bundle_lobby(Path(source_scenario["path"]))
        except (OSError, BadZipFile, PrepareLobbyError) as exc:
            return {
                "ok": False,
                "reason": "unreadable_source_scenario",
                "artifactId": artifact_id,
                "error": str(exc),
            }
        source_scenario["lobby"] = bundle.lobby
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        current_source = prepare_workspace.get("sourceScenario")
        if not isinstance(current_source, dict):
            current_source = {}
        prepare_workspace["sourceScenario"] = {**current_source, **source_scenario}
        return {
            "ok": True,
            "artifactId": artifact_id,
            "sourceScenario": _model_visible_source_scenario(
                prepare_workspace["sourceScenario"],
            ),
            "lobby": bundle.lobby,
        }

    def _scenario_id_from_manifest(self, manifest: dict | None) -> str | None:
        if not isinstance(manifest, dict):
            return None
        scenario_id = manifest.get("scenarioId")
        return scenario_id if isinstance(scenario_id, str) else None

    def _artifact_id_from_request_or_workspace(
        self,
        request: dict,
        workspace: dict,
    ) -> str | None:
        artifact_id = request.get("artifactId")
        if isinstance(artifact_id, str) and artifact_id.strip():
            return artifact_id.strip()
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        artifact_id = source_scenario.get("artifactId")
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None


def _model_visible_source_scenario(source_scenario: dict) -> dict:
    return {key: value for key, value in source_scenario.items() if key != "path"}
