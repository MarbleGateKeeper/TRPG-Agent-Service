from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.artifact_packages.contracts import (
    SCENARIO_TO_PREPARE_V2,
    package_satisfies_contract,
)
from trpg_service.runners.prepare_lobby import PrepareLobbyError, load_scenario_bundle_lobby
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact

SCENARIO_COUPLED_RESET_KEYS = (
    "tableChoices",
    "confirmationLedger",
    "contentExtensions",
    "contentExtensionDrafts",
    "draftArtifacts",
    "tableGenSetup",
    "selectedCastingDrafts",
    "sealedPreparedBundle",
)


@dataclass
class PrepareStageTools(ToolDefinitionProviderMixin):
    engine: Engine
    artifact_root: Path | None = None

    def _tool_handlers(self) -> dict:
        return {
            "read_scenario_lobby": self.read_scenario_lobby,
            "select_scenario_bundle": self.select_scenario_bundle,
        }

    def select_scenario_bundle(self, request: dict, workspace: dict) -> dict:
        artifact_id = request.get("artifactId")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            artifact_id = self._default_candidate_artifact_id(workspace)
            if artifact_id is None:
                return {
                    "ok": False,
                    "reason": "no_candidate_bundle",
                    "hint": (
                        "No visible scenario bundle candidate is available for "
                        "this group. Ask the author to seal or import a "
                        "scenario-to-prepare artifact package."
                    ),
                }
        else:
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
                }
            source_scenario = {
                "artifactId": artifact.id,
                "scenarioId": self._scenario_id_from_artifact(artifact),
                "path": self._artifact_path_value(artifact),
            }
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        previous = prepare_workspace.get("sourceScenario")
        previous_artifact_id = (
            _request_string(previous, "artifactId")
            if isinstance(previous, dict)
            else None
        )
        switching = previous_artifact_id not in (None, artifact_id)
        reset_keys = []
        if switching:
            reset_keys = _reset_scenario_coupled_state(prepare_workspace)
            _append_revision_log(
                prepare_workspace,
                tool="select_scenario_bundle",
                target={
                    "fromArtifactId": previous_artifact_id,
                    "toArtifactId": artifact_id,
                },
                source_event_ids=_string_list(request.get("sourceEventIds")),
            )
        prepare_workspace["sourceScenario"] = source_scenario
        result = {
            "ok": True,
            "sourceScenario": _model_visible_source_scenario(source_scenario),
            "scenarioSwitched": switching,
        }
        if reset_keys:
            result["resetKeys"] = reset_keys
        return result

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

    def _scenario_id_from_artifact(self, artifact) -> str | None:
        if isinstance(artifact.manifest, dict):
            artifact_id = artifact.manifest.get("id")
            if isinstance(artifact_id, str) and artifact_id.strip():
                return artifact_id.strip()
        return None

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

    def _default_candidate_artifact_id(self, workspace: dict) -> str | None:
        result = StageMaterialTools(
            self.engine,
            artifact_root=self._artifact_root(),
        ).list_artifact_candidates(
            {"contract": "scenario-to-prepare", "limit": 1},
            workspace,
        )
        if result.get("ok") is not True:
            return None
        candidates = result.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return None
        artifact_id = candidates[0].get("artifactId") if isinstance(candidates[0], dict) else None
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None


def _model_visible_source_scenario(source_scenario: dict) -> dict:
    return {key: value for key, value in source_scenario.items() if key != "path"}


def _reset_scenario_coupled_state(prepare_workspace: dict) -> list[str]:
    reset_keys = []
    for key in SCENARIO_COUPLED_RESET_KEYS:
        if key in prepare_workspace:
            prepare_workspace.pop(key, None)
            reset_keys.append(key)
    for draft in prepare_workspace.get("playerCharacterDrafts") or []:
        if not isinstance(draft, dict):
            continue
        draft["reviewStatus"] = "draft"
        draft.pop("confirmation", None)
    for seat in prepare_workspace.get("seatDrafts") or []:
        if isinstance(seat, dict):
            seat.pop("pcId", None)
    return reset_keys


def _append_revision_log(
    prepare_workspace: dict,
    *,
    tool: str,
    target: dict,
    source_event_ids: list[str],
) -> None:
    prepare_workspace.setdefault("revisionLog", []).append(
        {
            "tool": tool,
            "target": target,
            "sourceEventIds": source_event_ids,
        }
    )


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _artifact_satisfies_scenario_to_prepare(artifact, artifact_root: Path) -> bool:
    return (
        artifact.kind == "artifact-package"
        and _artifact_package_satisfies_scenario_to_prepare(artifact, artifact_root)
    )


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
