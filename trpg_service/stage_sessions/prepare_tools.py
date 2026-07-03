from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.artifact_packages.contracts import (
    SCENARIO_TO_PREPARE_V2,
    package_satisfies_contract,
)
from trpg_service.runners.prepare_lobby import PrepareLobbyError, load_scenario_bundle_lobby
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace


@dataclass
class PrepareStageTools:
    engine: Engine
    artifact_root: Path | None = None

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
            if not artifact_visible_to_workspace(artifact, workspace):
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if not _artifact_satisfies_scenario_to_prepare(artifact, self._artifact_root()):
                return {
                    "ok": False,
                    "reason": "invalid_scenario_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "domainType": artifact.domain_type,
                    "bundleStatus": artifact.bundle_status,
                }
            source_scenario = {
                "artifactId": artifact.id,
                "scenarioId": self._scenario_id_from_artifact(artifact),
                "path": self._artifact_path_value(artifact),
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
            if not artifact_visible_to_workspace(artifact, workspace):
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if artifact.path.startswith("memory://"):
                return {
                    "ok": False,
                    "reason": "unreadable_source_scenario",
                    "artifactId": artifact_id,
                }
            if not _artifact_satisfies_scenario_to_prepare(artifact, self._artifact_root()):
                return {
                    "ok": False,
                    "reason": "invalid_scenario_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "domainType": artifact.domain_type,
                    "bundleStatus": artifact.bundle_status,
                }
            source_scenario = {
                "artifactId": artifact.id,
                "scenarioId": self._scenario_id_from_artifact(artifact),
                "path": self._artifact_path_value(artifact),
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

    def _scenario_id_from_artifact(self, artifact) -> str | None:
        if isinstance(artifact.manifest, dict):
            artifact_id = artifact.manifest.get("id")
            if isinstance(artifact_id, str) and artifact_id.strip():
                return artifact_id.strip()
        return self._scenario_id_from_manifest(artifact.bundle_manifest)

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

    def _artifact_root(self) -> Path:
        if self.artifact_root is not None:
            return Path(self.artifact_root)
        if self.engine.url.database is not None:
            return Path(self.engine.url.database).parent / "artifacts"
        return Path("artifacts")

    def _artifact_path_value(self, artifact) -> str:
        if artifact.path.startswith("memory://"):
            return artifact.path
        return str(artifact_abs_path(artifact, self._artifact_root()))


def _model_visible_source_scenario(source_scenario: dict) -> dict:
    return {key: value for key, value in source_scenario.items() if key != "path"}


def _artifact_satisfies_scenario_to_prepare(artifact, artifact_root: Path) -> bool:
    if artifact.kind == "artifact-package":
        return _artifact_package_satisfies_scenario_to_prepare(artifact, artifact_root)
    return artifact_satisfies_bundle_contract(artifact, SCENARIO_TO_PREPARE)


def _artifact_package_satisfies_scenario_to_prepare(artifact, artifact_root: Path) -> bool:
    if artifact.path.startswith("memory://"):
        return False
    try:
        reader = ArtifactPackageReader(artifact_abs_path(artifact, artifact_root))
        return package_satisfies_contract(
            reader,
            SCENARIO_TO_PREPARE_V2,
            _artifact_prepare_audience(artifact),
        )
    except OSError:
        return False


def _artifact_prepare_audience(artifact) -> AudienceContext:
    group_id = (
        artifact.group_id
        or (artifact.source or {}).get("groupId")
        or ((artifact.manifest or {}).get("source") or {}).get("groupId")
    )
    return AudienceContext(
        group_id=group_id or "prepare",
        roles=frozenset({"group"}),
    )
