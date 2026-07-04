from dataclasses import dataclass
from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import BadZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageError,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifact_packages.contracts import (
    SCENARIO_TO_PREPARE_V2,
    PREPARED_SESSION_TO_RUN_V2,
    evaluate_contract,
    package_satisfies_contract,
)
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.runners.prepare_lobby import PrepareLobbyError, load_scenario_bundle_lobby
from trpg_service.storage.artifact_paths import relative_artifact_path
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_artifact
from trpg_service.stage_sessions.build_bundle_registration import stage_artifact_payload
from trpg_service.stage_sessions.prepare_content_extension_state import (
    prepare_content_extension_validation_state,
)
from trpg_service.stage_sessions.prepare_character_validation import (
    validate_confirmed_prepare_characters,
    validate_prepare_character_entry,
)
from trpg_service.stage_sessions.prepare_readiness import prepare_readiness_status
from trpg_service.stage_sessions.prepare_safety import missing_private_safety_term_error
from trpg_service.stage_sessions.workspace_tools import latest_draft_by_id


@dataclass
class StagePrepareBundleTools:
    engine: Engine
    artifact_root: Path
    validation_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {"seal_prepared_bundle": self.seal_prepared_bundle}

    def seal_prepared_bundle(self, request: dict, workspace: dict) -> dict:
        source_artifact_id = self._source_scenario_artifact_id(workspace)
        if source_artifact_id is None:
            readiness = prepare_readiness_status(workspace)
            return {
                "ok": False,
                "reason": "prepare_readiness_blocked",
                "readiness": readiness,
            }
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
            if not self._source_satisfies_scenario_to_prepare(source_artifact):
                return {
                    "ok": False,
                    "reason": "invalid_source_scenario",
                    "artifactId": source_artifact_id,
                    "kind": source_artifact.kind,
                    "domainType": source_artifact.domain_type,
                }
            if source_artifact.path.startswith("memory://"):
                return {
                    "ok": False,
                    "reason": "unreadable_source_scenario",
                    "artifactId": source_artifact_id,
                }
            source_path = artifact_abs_path(source_artifact, self.artifact_root)
            source_reader = ArtifactPackageReader(source_path)
            try:
                scenario_bundle = load_scenario_bundle_lobby(source_path)
            except (OSError, BadZipFile, PrepareLobbyError) as exc:
                return {
                    "ok": False,
                    "reason": "unreadable_source_scenario",
                    "artifactId": source_artifact_id,
                    "error": str(exc),
                }

            scenario_id = self._scenario_id(
                scenario_bundle.manifest,
                scenario_bundle.scenario,
            )
            readiness_workspace = self._readiness_workspace_for_seal(
                workspace,
                scenario_id=scenario_id,
                source_lobby=scenario_bundle.lobby,
            )
            readiness = prepare_readiness_status(readiness_workspace)
            if not readiness.get("ready"):
                return {
                    "ok": False,
                    "reason": "prepare_readiness_blocked",
                    "readiness": readiness,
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
            consistency_error = self._session_consistency_error(
                session_doc,
                readiness_workspace,
            )
            if consistency_error is not None:
                return {"ok": False, **consistency_error}
            if self.validation_bridge is None:
                return {"ok": False, "reason": "missing_validation_bridge"}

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
                prepare_workspace=readiness_workspace.get("prepareWorkspace"),
            )
            if not content_extension_validation["ok"]:
                return {
                    "ok": False,
                    "reason": "content_extension_validation_failed",
                    "contentExtensionValidation": content_extension_validation,
                }
            safe_id = self._safe_bundle_id(_request_string(request, "bundleId") or scenario_id)
            session_file = "content/session-public.json"
            run_state = self._build_initial_run_state(
                session_doc=session_doc,
                scenario=scenario_bundle.scenario,
                scenario_id=scenario_id,
                scenario_file="content/scenario.json",
                session_file=session_file,
            )
            public_session = self._public_session_doc(session_doc)
            run_public = self._public_run_state(run_state)
            private_seat_payloads = self._private_seat_payloads(session_doc, workspace)
            validation_report = {"status": "pending", "checks": []}
            prepared_spec = self._build_prepared_package_spec(
                scenario_manifest=scenario_bundle.manifest,
                scenario=scenario_bundle.scenario,
                scenario_id=scenario_id,
                safe_id=safe_id,
                source_artifact=source_artifact,
                source_reader=source_reader,
                draft_id=draft["id"],
                session_doc=public_session,
                run_public=run_public,
                run_gm=run_state,
                validation_report=validation_report,
                private_seat_payloads=private_seat_payloads,
            )
            seal_id = _request_string(request, "sealId") or f"stage-{uuid4().hex}"
            prepared_bundle_path = self._write_prepared_bundle(
                seal_id=seal_id,
                safe_id=safe_id,
                spec=prepared_spec,
            )
            validation_report = self._validate_prepared_outputs(
                seal_id=seal_id,
                session_file=session_file,
                session_doc=public_session,
                prepared_bundle_path=prepared_bundle_path,
            )
            if validation_report["status"] != "valid":
                return {
                    "ok": False,
                    "reason": "prepared_output_validation_failed",
                    "validationReport": validation_report,
                }
            prepared_spec = self._build_prepared_package_spec(
                scenario_manifest=scenario_bundle.manifest,
                scenario=scenario_bundle.scenario,
                scenario_id=scenario_id,
                safe_id=safe_id,
                source_artifact=source_artifact,
                source_reader=source_reader,
                draft_id=draft["id"],
                session_doc=public_session,
                run_public=run_public,
                run_gm=run_state,
                validation_report=validation_report,
                private_seat_payloads=private_seat_payloads,
            )
            prepared_bundle_path = self._write_prepared_bundle(
                seal_id=seal_id,
                safe_id=safe_id,
                spec=prepared_spec,
            )
            contract_check = self._validate_prepared_package_contract(
                prepared_bundle_path,
            )
            validation_report["checks"].append(contract_check)
            if not contract_check["ok"]:
                validation_report["status"] = "invalid"
                return {
                    "ok": False,
                    "reason": "prepared_output_validation_failed",
                    "validationReport": validation_report,
                }
            prepared_spec = self._build_prepared_package_spec(
                scenario_manifest=scenario_bundle.manifest,
                scenario=scenario_bundle.scenario,
                scenario_id=scenario_id,
                safe_id=safe_id,
                source_artifact=source_artifact,
                source_reader=source_reader,
                draft_id=draft["id"],
                session_doc=public_session,
                run_public=run_public,
                run_gm=run_state,
                validation_report=validation_report,
                private_seat_payloads=private_seat_payloads,
            )
            prepared_bundle_path = self._write_prepared_bundle(
                seal_id=seal_id,
                safe_id=safe_id,
                spec=prepared_spec,
            )
            artifact = self._register_prepared_bundle(
                session=session,
                path=prepared_bundle_path,
                manifest=prepared_spec.manifest.to_json_dict(),
                source_artifact_id=source_artifact.id,
                draft_id=draft["id"],
                validation_report=validation_report,
                prepare_seat_bindings=self._prepare_seat_bindings(workspace),
                workspace=workspace,
            )
            prepared_bundle = {
                **stage_artifact_payload(artifact),
                "draftId": draft["id"],
                "sourceArtifactId": source_artifact_id,
            }
            prepared_bundle_workspace = {**prepared_bundle, "path": str(prepared_bundle_path)}

        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        prepare_workspace["sealedPreparedBundle"] = prepared_bundle_workspace
        draft["sealedPreparedBundle"] = prepared_bundle_workspace
        return {
            "ok": True,
            "preparedBundle": prepared_bundle,
            "validationReport": validation_report,
            "contentExtensionValidation": content_extension_validation,
        }

    def _readiness_workspace_for_seal(
        self,
        workspace: dict,
        *,
        scenario_id: str,
        source_lobby: dict,
    ) -> dict:
        effective_workspace = copy.deepcopy(workspace) if isinstance(workspace, dict) else {}
        prepare_workspace = effective_workspace.setdefault("prepareWorkspace", {})
        if not isinstance(prepare_workspace, dict):
            effective_workspace["prepareWorkspace"] = {}
            prepare_workspace = effective_workspace["prepareWorkspace"]
        source_scenario = prepare_workspace.setdefault("sourceScenario", {})
        if not isinstance(source_scenario, dict):
            source_scenario = {}
            prepare_workspace["sourceScenario"] = source_scenario
        source_scenario["scenarioId"] = scenario_id
        source_scenario["lobby"] = copy.deepcopy(source_lobby)
        _adapt_content_extensions_for_readiness(prepare_workspace)
        return effective_workspace

    def _source_scenario_artifact_id(self, workspace: dict) -> str | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        artifact_id = source_scenario.get("artifactId")
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None

    def _validate_content_extensions(
        self,
        source_path: Path,
        session_doc: dict,
        *,
        prepare_workspace: dict | None = None,
    ) -> dict:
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
            state=prepare_content_extension_validation_state(
                prepare_workspace,
                session=session_doc,
                content_extensions=extensions,
            ),
        )
        return {"ok": result.ok, "errors": result.errors}

    def _source_satisfies_scenario_to_prepare(self, artifact) -> bool:
        if artifact.kind != "artifact-package" or artifact.path.startswith("memory://"):
            return False
        try:
            reader = ArtifactPackageReader(
                artifact_abs_path(artifact, self.artifact_root)
            )
            return package_satisfies_contract(
                reader,
                SCENARIO_TO_PREPARE_V2,
                _artifact_prepare_audience(artifact),
            )
        except OSError:
            return False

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

    def _session_consistency_error(
        self,
        session_doc: dict,
        workspace: dict,
    ) -> dict | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        player_characters = session_doc.get("playerCharacters")
        if not isinstance(player_characters, list):
            player_characters = []
        confirmed_drafts = {}
        casting_by_pc_id = {}
        for draft in prepare_workspace.get("playerCharacterDrafts") or []:
            if not isinstance(draft, dict) or draft.get("reviewStatus") != "confirmed":
                continue
            pc_id = _request_string(draft, "pcId")
            character = draft.get("character")
            if pc_id is None or not isinstance(character, dict):
                continue
            confirmed_drafts[pc_id] = character
            casting_by_pc_id[pc_id] = _request_string(draft, "castingOptionRef")
        session_pc_ids = set()
        for character in player_characters:
            if not isinstance(character, dict):
                continue
            pc_id = _request_string(character, "id")
            if pc_id is None:
                continue
            session_pc_ids.add(pc_id)
            validation_error = validate_prepare_character_entry(
                prepare_workspace=prepare_workspace,
                pc_id=pc_id,
                character=character,
                casting_option_ref=casting_by_pc_id.get(pc_id),
                strict_required=True,
            )
            if validation_error is not None:
                return _without_ok(validation_error)
            confirmed_character = confirmed_drafts.get(pc_id)
            if confirmed_character is None:
                return {"reason": "missing_character_confirmation", "pcId": pc_id}
            if json.dumps(character, sort_keys=True) != json.dumps(
                confirmed_character,
                sort_keys=True,
            ):
                return {"reason": "session_character_mismatch", "pcId": pc_id}
        missing_pc_ids = sorted(set(confirmed_drafts) - session_pc_ids)
        if missing_pc_ids:
            return {
                "reason": "missing_confirmed_character_in_session",
                "pcId": missing_pc_ids[0],
            }
        validation_error = validate_confirmed_prepare_characters(prepare_workspace)
        if validation_error is not None:
            return _without_ok(validation_error)
        return None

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
        return latest_draft_by_id(
            workspace.get("draftVersions"),
            draft_id,
            draft_type="session",
        )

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
        if session_doc.get("contentExtensions"):
            run_state["contentExtensions"] = session_doc["contentExtensions"]
        safety = session_doc.get("safety")
        if isinstance(safety, dict):
            run_state["safety"] = json.loads(json.dumps(safety, ensure_ascii=False))
        seat_secrets = self._seat_secrets(session_doc)
        if seat_secrets:
            run_state["seatSecrets"] = seat_secrets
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

    def _public_session_doc(self, session_doc: dict) -> dict:
        public_doc = json.loads(json.dumps(session_doc, ensure_ascii=False))
        public_seats = []
        for seat in public_doc.get("seats") or []:
            if not isinstance(seat, dict):
                public_seats.append(seat)
                continue
            public_seats.append(
                {key: value for key, value in seat.items() if key != "secretObjective"}
            )
        if public_seats:
            public_doc["seats"] = public_seats
        safety = public_doc.get("safety")
        if isinstance(safety, dict):
            safety.pop("perPlayer", None)
        return public_doc

    def _public_run_state(self, run_state: dict) -> dict:
        public_state = json.loads(json.dumps(run_state, ensure_ascii=False))
        overlay = ((public_state.get("worldState") or {}).get("overlay") or {})
        overlay.pop("secretObjectives", None)
        public_state.pop("seatSecrets", None)
        safety = public_state.get("safety")
        if isinstance(safety, dict):
            safety.pop("perPlayer", None)
        return public_state

    def _seat_secrets(self, session_doc: dict) -> dict[str, dict]:
        secrets: dict[str, dict] = {}
        for seat in session_doc.get("seats") or []:
            if not isinstance(seat, dict) or "secretObjective" not in seat:
                continue
            seat_id = _request_string(seat, "seatId") or _request_string(seat, "seat")
            if seat_id is None:
                continue
            payload = {
                key: seat[key]
                for key in ("pcId", "secretObjective")
                if key in seat
            }
            if payload:
                secrets[seat_id] = payload
        return secrets

    def _private_seat_payloads(self, session_doc: dict, workspace: dict) -> dict[str, dict]:
        payloads: dict[str, dict] = {}
        for seat in session_doc.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            seat_id = _request_string(seat, "seatId") or _request_string(seat, "seat")
            if seat_id is None:
                continue
            private_payload = {
                key: seat[key]
                for key in ("seatId", "pcId", "secretObjective")
                if key in seat
            }
            if "secretObjective" in private_payload:
                payloads[seat_id] = private_payload
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return payloads
        safety_draft = prepare_workspace.get("safetyDraft")
        if not isinstance(safety_draft, dict):
            return payloads
        for term in safety_draft.get("privateTerms") or []:
            if not isinstance(term, dict):
                continue
            seat_id = _request_string(term, "seat")
            if seat_id is None:
                continue
            payload = payloads.setdefault(seat_id, {"seatId": seat_id})
            payload["privateSafety"] = {
                key: term[key]
                for key in ("lines", "veils", "noConcerns", "sourceEventIds")
                if key in term
            }
        return payloads

    def _build_prepared_package_spec(
        self,
        *,
        scenario_manifest: dict,
        scenario: dict,
        scenario_id: str,
        safe_id: str,
        source_artifact: ArtifactRecord,
        source_reader: ArtifactPackageReader,
        draft_id: str,
        session_doc: dict,
        run_public: dict,
        run_gm: dict,
        validation_report: dict,
        private_seat_payloads: dict[str, dict],
    ) -> ArtifactPackageSpec:
        source_manifest = source_artifact.manifest or scenario_manifest
        carried_members, carried_contents = _carried_source_members(source_reader)
        carried_member_ids = {member.id for member in carried_members}
        read_profiles = _prepared_read_profiles(carried_member_ids)
        entity_index, chunk_refs = _carried_indexes(source_reader)
        manifest = ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="prepared-session",
            schema_version=str(scenario_manifest.get("schemaVersion") or "0.1"),
            id=f"{safe_id}.prepared-session",
            title=f"{safe_id} prepared session",
            stage=PackageStage(produced_by="prepare", handoff_to="run"),
            primary_member_id="session.public",
            created_at=datetime.now(timezone.utc),
            source={
                "type": "prepare-world-stage",
                "sourceArtifactId": source_artifact.id,
                "sourceScenarioId": source_manifest.get("id") or scenario_id,
                "draftId": draft_id,
            },
            capabilities={
                "preparedSession": {
                    "sessionMemberId": "session.public",
                    "scenarioMemberId": "scenario.carried",
                    "runPublicMemberId": "run.initial-public",
                    "runGmMemberId": "run.initial-gm",
                },
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                    ],
                    "gmReadFirst": ["run.initial-gm"],
                },
            },
            dependencies=tuple(source_reader.manifest().dependencies)
            or _prepared_dependency_entries(scenario_manifest.get("dependencies") or []),
        )
        members = [
            _package_member(
                "session.public",
                "content/session-public.json",
                "session-public",
                "Public prepared session.",
                audiences=_group_audiences(),
            ),
            _package_member(
                "scenario.carried",
                "content/scenario.json",
                "scenario",
                "Carried scenario for run.",
                audiences=_group_audiences(),
            ),
            _package_member(
                "run.initial-public",
                "runtime/initial-public.json",
                "run-public",
                "Initial public run state.",
                audiences=_group_audiences(),
            ),
            _package_member(
                "run.initial-gm",
                "runtime/initial-gm.json",
                "run-gm",
                "Initial GM run state.",
                audiences=(
                    MemberAudience("gm"),
                    MemberAudience("service"),
                    MemberAudience("audit"),
                ),
            ),
            _package_member(
                "provenance.prepare",
                "content/provenance-prepare.json",
                "provenance",
                "Prepare-stage provenance.",
                audiences=_audit_audiences(),
            ),
            _package_member(
                "validation.prepared-session",
                "audit/validation-prepared-session.json",
                "validation-report",
                "Prepared-session validation report.",
                audiences=_audit_audiences(),
            ),
            _package_member(
                "index.human",
                "content/index.md",
                "human-index",
                "Human-readable prepared-session index.",
                audiences=_group_audiences(),
            ),
            *carried_members,
        ]
        member_contents = {
            "session.public": session_doc,
            "scenario.carried": scenario,
            "run.initial-public": run_public,
            "run.initial-gm": run_gm,
            "provenance.prepare": {
                "producingStage": "prepare",
                "sourceArtifactId": source_artifact.id,
                "scenarioId": scenario_id,
                "draftId": draft_id,
            },
            "validation.prepared-session": validation_report,
            "index.human": "\n".join(
                [
                    f"# {safe_id} prepared session",
                    "",
                    "- Session: `content/session-public.json`",
                    "- Scenario: `content/scenario.json`",
                    "- Run: `runtime/initial-public.json`",
                ]
            ),
            **carried_contents,
        }
        for seat_id, payload in sorted(private_seat_payloads.items()):
            member_id = f"session.private-seat-{seat_id}"
            members.append(
                _package_member(
                    member_id,
                    f"private/session-seat-{seat_id}.json",
                    "session-seat-private",
                    f"Private prepared data for seat {seat_id}.",
                    audiences=(MemberAudience("seat", seat_id=seat_id),),
                )
            )
            member_contents[member_id] = payload
        return ArtifactPackageSpec(
            manifest=manifest,
            members=members,
            read_profiles=read_profiles,
            entity_index=tuple(entity_index),
            chunk_refs=tuple(chunk_refs),
            provenance=member_contents["provenance.prepare"],
            member_contents=member_contents,
        )

    def _write_prepared_bundle(
        self,
        seal_id: str,
        safe_id: str,
        spec: ArtifactPackageSpec,
    ) -> Path:
        target_dir = self.artifact_root / "prepared" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        written = ArtifactPackageWriter(target_dir).write(
            spec,
            file_name=f"{safe_id}.artifact-package.zip",
        )
        return written.path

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
        session_path = validation_dir / Path(session_file).name
        session_path.write_text(
            json.dumps(session_doc, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )

        result = self.validation_bridge.validate(session_path)
        report["checks"].append(self._bridge_result_payload("validate-session", result))
        if not result.ok:
            report["status"] = "invalid"
        return report

    def _validate_prepared_package_contract(self, prepared_bundle_path: Path) -> dict:
        try:
            reader = ArtifactPackageReader(prepared_bundle_path)
            reader.validate_metadata()
            contract_result = evaluate_contract(
                reader,
                PREPARED_SESSION_TO_RUN_V2,
                _service_audience(),
            )
            return {
                "check": "prepared-to-run-contract",
                "ok": contract_result.ok,
                "reason": contract_result.reason,
            }
        except ArtifactPackageError as error:
            return {
                "check": "prepared-to-run-contract",
                "ok": False,
                "reason": f"{error.reason}: {error.detail}",
            }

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
            kind="artifact-package",
            project_id=None,
            path=relative_artifact_path(path, self.artifact_root),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            validation_status=validation_report.get("status") or "skipped",
            validation_report=validation_report,
            package_format_version=manifest.get("artifactFormatVersion"),
            package_kind=manifest.get("packageKind"),
            domain_type=manifest.get("domainType"),
            stage_produced_by=(manifest.get("stage") or {}).get("producedBy"),
            stage_handoff_to=(manifest.get("stage") or {}).get("handoffTo"),
            primary_member_id=manifest.get("primaryMemberId"),
            manifest=manifest,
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


def _without_ok(value: dict) -> dict:
    return {key: item for key, item in value.items() if key != "ok"}


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _adapt_content_extensions_for_readiness(prepare_workspace: dict) -> None:
    content_extensions = prepare_workspace.get("contentExtensions")
    if not isinstance(content_extensions, list):
        return
    prepare_workspace["contentExtensions"] = [
        _readiness_content_extension_item(item) for item in content_extensions
    ]


def _readiness_content_extension_item(item):
    if not isinstance(item, dict):
        return item
    if "id" not in item:
        return {}
    extension_id = item.get("id")
    if isinstance(extension_id, str):
        extension_id = extension_id.strip()
    return {**item, "id": extension_id}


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


def _service_audience() -> AudienceContext:
    return AudienceContext(roles=frozenset({"service"}))


def _group_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("group"),)


def _audit_audiences() -> tuple[MemberAudience, ...]:
    return (MemberAudience("audit"),)


def _carried_source_members(
    source_reader: ArtifactPackageReader,
) -> tuple[tuple[ArtifactMember, ...], dict[str, bytes]]:
    members: list[ArtifactMember] = []
    contents: dict[str, bytes] = {}
    audience = _service_audience()
    for member in source_reader.all_members():
        if not (
            member.id.startswith("dependency.")
            or member.id.startswith("quality.")
        ):
            continue
        members.append(member)
        contents[member.id] = source_reader.read_member(member.id, audience).bytes
    return tuple(members), contents


def _prepared_read_profiles(member_ids: set[str]) -> dict[str, ReadProfile]:
    run_entries = [
        ReadPlanEntry(ref="session.public", inline="full", max_tokens=2500),
        ReadPlanEntry(ref="run.initial-gm", inline="full", max_tokens=3000),
        ReadPlanEntry(ref="run.initial-public", inline="summary"),
        ReadPlanEntry(ref="scenario.carried", inline="none"),
    ]
    if "quality.playability-contract" in member_ids:
        run_entries.append(
            ReadPlanEntry(ref="quality.playability-contract", inline="summary")
        )
    if "quality.play-unit-graph" in member_ids:
        run_entries.append(ReadPlanEntry(ref="quality.play-unit-graph", inline="none"))
    if "quality.generation-contract" in member_ids:
        run_entries.append(
            ReadPlanEntry(ref="quality.generation-contract", inline="none")
        )
    return {
        "run": ReadProfile(
            read=tuple(run_entries),
            forbidden=("audit.*", "index.human"),
        ),
        "audit": ReadProfile(
            read=(ReadPlanEntry(ref="validation.prepared-session", inline="full"),),
        ),
    }


def _carried_indexes(
    source_reader: ArtifactPackageReader,
) -> tuple[list[dict], list[dict]]:
    ai_index = source_reader.raw_ai_index_document()
    return (
        [_rewrite_carried_member_ref(entry) for entry in ai_index.get("entityIndex", [])],
        [_rewrite_carried_member_ref(entry) for entry in ai_index.get("chunkRefs", [])],
    )


def _rewrite_carried_member_ref(entry) -> dict:
    if not isinstance(entry, dict):
        return {}
    rewritten = dict(entry)
    if rewritten.get("memberId") == "scenario.main":
        rewritten["memberId"] = "scenario.carried"
    return rewritten


def _package_member(
    member_id: str,
    path: str,
    role: str,
    summary: str,
    *,
    media_type: str | None = None,
    schema: str | None = None,
    audiences: tuple[MemberAudience, ...],
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type or _media_type_for_path(path),
        schema=schema,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
        chunking=None,
    )


def _media_type_for_path(path: str) -> str:
    if path.endswith(".json"):
        return "application/json"
    if path.endswith(".md"):
        return "text/markdown"
    return "application/octet-stream"


def _prepared_dependency_entries(dependencies: list) -> list:
    # v1 producer compatibility, removed in Phase 2b. The current prepare
    # writer copies dependency declarations but not dependency members, so it
    # must not claim v2 self-contained member prefixes until Task 2b.3 carries
    # those members into the prepared package.
    normalized = []
    for dependency in dependencies:
        if isinstance(dependency, dict):
            entry = dict(dependency)
            entry.pop("memberPrefix", None)
            normalized.append(entry)
        else:
            normalized.append(dependency)
    return normalized
