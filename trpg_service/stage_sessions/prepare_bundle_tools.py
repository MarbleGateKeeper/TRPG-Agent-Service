from dataclasses import dataclass
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    SCENARIO_TO_PREPARE,
    artifact_satisfies_bundle_contract,
)
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.runners.prepare_lobby import PrepareLobbyError, load_scenario_bundle_lobby
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_artifact
from trpg_service.stage_sessions.prepare_safety import missing_private_safety_term_error


@dataclass
class StagePrepareBundleTools:
    engine: Engine
    artifact_root: Path
    validation_bridge: object | None = None
    bundle_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {"seal_prepared_bundle": self.seal_prepared_bundle}

    def seal_prepared_bundle(self, request: dict, workspace: dict) -> dict:
        source_artifact_id = self._source_scenario_artifact_id(workspace)
        if source_artifact_id is None:
            return {"ok": False, "reason": "missing_source_scenario"}
        draft = self._session_draft(request, workspace)
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": request.get("draftId"),
            }
        session_doc = draft.get("content")
        if not isinstance(session_doc, dict):
            return {"ok": False, "reason": "invalid_session_draft"}

        with session_scope(self.engine) as session:
            source_artifact = get_artifact(session, source_artifact_id)
            if source_artifact is None:
                return {
                    "ok": False,
                    "reason": "source_scenario_not_found",
                    "artifactId": source_artifact_id,
                }
            if not artifact_satisfies_bundle_contract(source_artifact, SCENARIO_TO_PREPARE):
                return {
                    "ok": False,
                    "reason": "invalid_source_scenario",
                    "artifactId": source_artifact_id,
                    "kind": source_artifact.kind,
                    "bundleStatus": source_artifact.bundle_status,
                }
            if source_artifact.path.startswith("memory://"):
                return {
                    "ok": False,
                    "reason": "unreadable_source_scenario",
                    "artifactId": source_artifact_id,
                }
            source_path = Path(source_artifact.path)
            try:
                scenario_bundle = load_scenario_bundle_lobby(source_path)
            except (OSError, BadZipFile, PrepareLobbyError) as exc:
                return {
                    "ok": False,
                    "reason": "unreadable_source_scenario",
                    "artifactId": source_artifact_id,
                    "error": str(exc),
                }

            readiness_error = self._readiness_error(
                session_doc,
                workspace,
                source_lobby=scenario_bundle.lobby,
            )
            if readiness_error is not None:
                if isinstance(readiness_error, dict):
                    return {"ok": False, **readiness_error}
                return {"ok": False, "reason": readiness_error}
            if self.validation_bridge is None or self.bundle_bridge is None:
                return {"ok": False, "reason": "missing_validation_bridge"}

            scenario_file = self._scenario_file(scenario_bundle.manifest)
            scenario_id = self._scenario_id(
                scenario_bundle.manifest,
                scenario_bundle.scenario,
            )
            session_scenario_id = (session_doc.get("meta") or {}).get("scenarioId")
            if session_scenario_id and session_scenario_id != scenario_id:
                return {
                    "ok": False,
                    "reason": "scenario_id_mismatch",
                    "expected": scenario_id,
                    "actual": session_scenario_id,
                }
            content_extension_validation = self._validate_content_extensions(
                source_path,
                session_doc,
            )
            if not content_extension_validation["ok"]:
                return {
                    "ok": False,
                    "reason": "content_extension_validation_failed",
                    "contentExtensionValidation": content_extension_validation,
                }
            safe_id = self._safe_bundle_id(_request_string(request, "bundleId") or scenario_id)
            session_file = f"{safe_id}.session.json"
            run_file = f"{safe_id}.run.json"
            run_state = self._build_initial_run_state(
                session_doc=session_doc,
                scenario=scenario_bundle.scenario,
                scenario_id=scenario_id,
                scenario_file=scenario_file,
                session_file=session_file,
            )
            prepared_manifest = self._build_prepared_manifest(
                scenario_manifest=scenario_bundle.manifest,
                scenario_id=scenario_id,
                session_file=session_file,
                scenario_file=scenario_file,
                run_file=run_file,
            )
            seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
            prepared_bundle_path = self._write_prepared_bundle(
                source_bundle_path=source_path,
                seal_id=seal_id,
                safe_id=safe_id,
                manifest=prepared_manifest,
                session_file=session_file,
                session_doc=session_doc,
                run_file=run_file,
                run_state=run_state,
            )
            validation_report = self._validate_prepared_outputs(
                seal_id=seal_id,
                session_file=session_file,
                session_doc=session_doc,
                prepared_bundle_path=prepared_bundle_path,
            )
            if validation_report["status"] != "valid":
                return {
                    "ok": False,
                    "reason": "prepared_output_validation_failed",
                    "validationReport": validation_report,
                }
            artifact = self._register_prepared_bundle(
                session=session,
                path=prepared_bundle_path,
                manifest=prepared_manifest,
                source_artifact_id=source_artifact.id,
                draft_id=draft["id"],
                validation_report=validation_report,
                prepare_seat_bindings=self._prepare_seat_bindings(workspace),
                workspace=workspace,
            )
            prepared_bundle = {
                "artifactId": artifact.id,
                "draftId": draft["id"],
                "sourceArtifactId": source_artifact_id,
                "validationStatus": artifact.validation_status,
            }
            prepared_bundle_workspace = {**prepared_bundle, "path": artifact.path}

        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        prepare_workspace["sealedPreparedBundle"] = prepared_bundle_workspace
        draft["sealedPreparedBundle"] = prepared_bundle_workspace
        return {
            "ok": True,
            "preparedBundle": prepared_bundle,
            "validationReport": validation_report,
            "contentExtensionValidation": content_extension_validation,
        }

    def _source_scenario_artifact_id(self, workspace: dict) -> str | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        artifact_id = source_scenario.get("artifactId")
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None

    def _validate_content_extensions(self, source_path: Path, session_doc: dict) -> dict:
        extensions = session_doc.get("contentExtensions")
        if not extensions:
            return {"ok": True, "errors": []}
        if not isinstance(extensions, list):
            return {
                "ok": False,
                "errors": [
                    {
                        "id": None,
                        "type": None,
                        "message": "contentExtensions must be a list",
                    }
                ],
            }
        result = validate_content_extensions(
            source_path,
            extensions,
            stage="prepare",
            state={"session": session_doc},
        )
        return {"ok": result.ok, "errors": result.errors}

    def _readiness_error(
        self,
        session_doc: dict,
        workspace: dict,
        *,
        source_lobby: dict | None = None,
    ) -> str | dict | None:
        content_mode = self._content_mode(workspace, source_lobby=source_lobby)
        is_toolkit = content_mode in {"toolkit-generator", "hybrid"}
        if is_toolkit and not isinstance(session_doc.get("tableGenSetup"), dict):
            return "missing_table_gen_setup"
        player_characters = session_doc.get("playerCharacters")
        if not isinstance(player_characters, list):
            player_characters = []
        if not is_toolkit and not player_characters:
            return "missing_confirmed_player_characters"
        if not is_toolkit and not _request_string(session_doc, "selectedDifficulty"):
            return "missing_selected_difficulty"
        safety = session_doc.get("safety")
        if not isinstance(safety, dict) or not _request_string(safety, "stopSignal"):
            return "missing_safety"
        private_safety_error = self._private_safety_error(safety, workspace)
        if private_safety_error is not None:
            return private_safety_error
        confirmation_error = self._confirmation_error(
            player_characters=player_characters,
            workspace=workspace,
        )
        if confirmation_error is not None:
            return confirmation_error
        return None

    def _content_mode(self, workspace: dict, *, source_lobby: dict | None = None) -> str:
        if isinstance(source_lobby, dict):
            return _request_string(source_lobby, "contentMode") or "authored-scenario"
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return "authored-scenario"
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return "authored-scenario"
        lobby = source_scenario.get("lobby")
        if not isinstance(lobby, dict):
            return "authored-scenario"
        return _request_string(lobby, "contentMode") or "authored-scenario"

    def _private_safety_error(self, safety: dict, workspace: dict) -> dict | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        return missing_private_safety_term_error(prepare_workspace, safety)

    def _confirmation_error(
        self,
        *,
        player_characters: list,
        workspace: dict,
    ) -> str | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return "missing_table_confirmation"
        ledger = prepare_workspace.get("confirmationLedger")
        if not isinstance(ledger, dict):
            return "missing_table_confirmation"
        confirmed_pc_ids = {
            character["id"]
            for character in player_characters
            if isinstance(character, dict) and isinstance(character.get("id"), str)
        }
        ledger_pc_ids = {
            confirmation["pcId"]
            for confirmation in ledger.get("playerCharacters") or []
            if isinstance(confirmation, dict)
            and isinstance(confirmation.get("pcId"), str)
            and _request_string(confirmation, "summary") is not None
            and _string_list(confirmation.get("sourceEventIds"))
        }
        if not confirmed_pc_ids <= ledger_pc_ids:
            return "missing_character_confirmation"
        table_confirmation = ledger.get("table")
        if not (
            isinstance(table_confirmation, dict)
            and _request_string(table_confirmation, "summary") is not None
            and _string_list(table_confirmation.get("sourceEventIds"))
        ):
            return "missing_table_confirmation"
        return None

    def _session_draft(self, request: dict, workspace: dict) -> dict | None:
        draft_id = _request_string(request, "draftId")
        if draft_id is None:
            draft_id = self._current_session_draft_id(workspace)
        if draft_id is None:
            return None
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == "session":
                return draft
        return None

    def _current_session_draft_id(self, workspace: dict) -> str | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        draft_artifacts = prepare_workspace.get("draftArtifacts")
        if not isinstance(draft_artifacts, dict):
            return None
        session_pointer = draft_artifacts.get("session")
        if not isinstance(session_pointer, dict):
            return None
        draft_id = session_pointer.get("draftId")
        return draft_id.strip() if isinstance(draft_id, str) and draft_id.strip() else None

    def _scenario_file(self, manifest: dict) -> str:
        primary = manifest.get("primary") if isinstance(manifest, dict) else None
        file_name = primary.get("file") if isinstance(primary, dict) else None
        return file_name if isinstance(file_name, str) and file_name else "scenario.scn.json"

    def _scenario_id(self, manifest: dict, scenario: dict) -> str:
        return (
            ((scenario.get("meta") or {}).get("scenarioId"))
            or manifest.get("scenarioId")
            or "scenario"
        )

    def _safe_bundle_id(self, scenario_id: str) -> str:
        safe_id = re.sub(r"[^\w.-]+", "-", scenario_id, flags=re.UNICODE).strip(".-")
        return safe_id or "scenario"

    def _build_initial_run_state(
        self,
        session_doc: dict,
        scenario: dict,
        scenario_id: str,
        scenario_file: str,
        session_file: str,
    ) -> dict:
        scenario_meta = scenario.get("meta") or {}
        run_state = {
            "meta": {
                "campaignId": f"camp_{self._safe_bundle_id(scenario_id)}",
                "schemaVersion": "0.1",
            },
            "activeScenario": {
                "scenarioId": scenario_id,
                "scenarioRef": scenario_file,
                "sessionRef": session_file,
            },
            "worldState": {
                "basePins": scenario_meta.get("backgroundPackages") or [],
                "overlay": {},
            },
            "party": self._run_party(session_doc),
            "sessionLog": [],
            "pending": [],
            "focusMemory": [],
        }
        secret_objectives = self._run_secret_objective_overlay(session_doc)
        if secret_objectives:
            run_state["worldState"]["overlay"]["secretObjectives"] = secret_objectives
        if session_doc.get("contentExtensions"):
            run_state["contentExtensions"] = session_doc["contentExtensions"]
        return run_state

    def _run_party(self, session_doc: dict) -> list[dict]:
        seat_by_pc = {
            seat["pcId"]: seat["seatId"]
            for seat in session_doc.get("seats") or []
            if isinstance(seat, dict)
            and isinstance(seat.get("pcId"), str)
            and isinstance(seat.get("seatId"), str)
        }
        party: list[dict] = []
        for character in session_doc.get("playerCharacters") or []:
            if not isinstance(character, dict):
                party.append(character)
                continue
            party_member = dict(character)
            seat_id = seat_by_pc.get(character.get("id"))
            if seat_id:
                party_member["seatId"] = seat_id
            party.append(party_member)
        return party

    def _run_secret_objective_overlay(self, session_doc: dict) -> list[dict]:
        objectives: list[dict] = []
        for seat in session_doc.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            secret_objective = seat.get("secretObjective")
            pc_id = seat.get("pcId")
            seat_id = seat.get("seatId")
            if not secret_objective or not pc_id or not seat_id:
                continue
            objectives.append(
                {
                    "seatId": seat_id,
                    "pcId": pc_id,
                    "audience": [pc_id],
                    "secretObjective": secret_objective,
                }
            )
        return objectives

    def _build_prepared_manifest(
        self,
        scenario_manifest: dict,
        scenario_id: str,
        session_file: str,
        scenario_file: str,
        run_file: str,
    ) -> dict:
        manifest = {
            "bundleType": "prepared",
            "schemaVersion": scenario_manifest.get("schemaVersion", "0.1"),
            "scenarioId": scenario_id,
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": session_file},
            "carriedScenario": {"file": scenario_file},
            "liveSave": {"file": run_file},
        }
        for key in ("okfVersion", "vendoredDependencies", "shards", "mustNotContain"):
            if key in scenario_manifest:
                manifest[key] = scenario_manifest[key]
        return manifest

    def _write_prepared_bundle(
        self,
        source_bundle_path: Path,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        session_file: str,
        session_doc: dict,
        run_file: str,
        run_state: dict,
    ) -> Path:
        target_dir = self.artifact_root / "prepared" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{safe_id}.prepared-bundle.zip"
        with ZipFile(source_bundle_path, "r") as source, ZipFile(target, "w") as output:
            for member in source.infolist():
                if member.filename == "manifest.json":
                    continue
                if member.filename in {session_file, run_file}:
                    continue
                output.writestr(member, source.read(member.filename))
            output.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                session_file,
                json.dumps(session_doc, ensure_ascii=False, indent=2, sort_keys=True),
            )
            output.writestr(
                run_file,
                json.dumps(run_state, ensure_ascii=False, indent=2, sort_keys=True),
            )
        return target

    def _validate_prepared_outputs(
        self,
        seal_id: str,
        session_file: str,
        session_doc: dict,
        prepared_bundle_path: Path,
    ) -> dict:
        report: dict = {"status": "valid", "checks": []}
        validation_dir = self.artifact_root / "prepared" / seal_id / ".validation"
        validation_dir.mkdir(parents=True, exist_ok=True)
        session_path = validation_dir / session_file
        session_path.write_text(
            json.dumps(session_doc, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )

        result = self.validation_bridge.validate(session_path)
        report["checks"].append(self._bridge_result_payload("validate-session", result))
        if not result.ok:
            report["status"] = "invalid"

        result = self.bundle_bridge.verify(prepared_bundle_path)
        report["checks"].append(self._bridge_result_payload("verify-prepared-bundle", result))
        if not result.ok:
            report["status"] = "invalid"
        return report

    def _bridge_result_payload(self, check: str, result) -> dict:
        return {
            "check": check,
            "ok": bool(result.ok),
            "returncode": getattr(result, "returncode", None),
            "stdout": getattr(result, "stdout", ""),
            "stderr": getattr(result, "stderr", ""),
            "command": list(getattr(result, "command", [])),
        }

    def _register_prepared_bundle(
        self,
        session,
        path: Path,
        manifest: dict,
        source_artifact_id: str,
        draft_id: str,
        validation_report: dict,
        prepare_seat_bindings: dict[str, str],
        workspace: dict,
    ) -> ArtifactRecord:
        source = {
            "type": "prepare-world-stage",
            "sourceArtifactId": source_artifact_id,
            "draftId": draft_id,
        }
        source.update(_runtime_source_context(workspace))
        if prepare_seat_bindings:
            source["prepareSeatBindings"] = prepare_seat_bindings
        artifact = ArtifactRecord(
            kind="prepared-bundle",
            project_id=None,
            path=str(path),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            schema_name=None,
            validation_status=validation_report.get("status") or "skipped",
            validation_report=validation_report,
            bundle_status="valid",
            bundle_manifest=manifest,
            source=source,
        )
        return add_artifact(session, artifact)

    def _prepare_seat_bindings(self, workspace: dict) -> dict[str, str]:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return {}
        bindings = {}
        for binding in prepare_workspace.get("seatBindings") or []:
            if not isinstance(binding, dict):
                continue
            platform = _request_string(binding, "platform") or "napcat"
            if platform != "napcat":
                continue
            user_id = _request_string(binding, "userId")
            seat_id = _request_string(binding, "seatId")
            if user_id and seat_id:
                bindings[user_id] = seat_id
        return bindings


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


def _runtime_source_context(workspace: dict) -> dict:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return {}
    source = {}
    for source_key, runtime_key in (("groupId", "groupId"), ("userId", "userId")):
        value = runtime_context.get(runtime_key)
        if isinstance(value, str) and value.strip():
            source[source_key] = value.strip()
    return source
