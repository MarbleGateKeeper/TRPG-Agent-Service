from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.artifact_packages.addressing import prepared_session_member_id
from trpg_service.artifact_packages.contracts import (
    PREPARED_SESSION_TO_RUN_V2,
    package_satisfies_contract,
)
from trpg_service.artifact_packages.models import ArtifactPackageError, AudienceContext
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace
from trpg_service.stage_sessions.build_bundle_registration import stage_artifact_payload
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.camp_package_assembly import write_camp_package
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    create_run,
    create_table,
    get_artifact,
    get_napcat_binding_by_group,
    get_run,
    get_table,
    upsert_napcat_binding,
    upsert_seat_binding,
)
from trpg_service.storage.run_artifacts import register_initial_run_from_prepared_bundle

MAX_SCENARIO_SLICE_IDS = 20
_SCENARIO_SLICE_MAX_DEPTH = 4
_SCENARIO_SLICE_MAX_DICT_FIELDS = 12
_SCENARIO_SLICE_MAX_LIST_ITEMS = 3
_SCENARIO_SLICE_MAX_STRING_LENGTH = 120


@dataclass
class RunStageTools(ToolDefinitionProviderMixin):
    engine: Engine
    artifact_root: Path | None = None
    validation_bridge: object | None = None

    def _tool_handlers(self) -> dict:
        return {
            "select_prepared_bundle": self.select_prepared_bundle,
            "read_prepared_bundle_context": self.read_prepared_bundle_context,
            "read_relevant_scenario_slice": self.read_relevant_scenario_slice,
            "seal_campaign_wrapup": self.seal_campaign_wrapup,
            "start_run_from_prepared_bundle": self.start_run_from_prepared_bundle,
        }

    def select_prepared_bundle(self, request: dict, workspace: dict) -> dict:
        artifact_id = request.get("artifactId")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            artifact_id = self._default_candidate_artifact_id(workspace)
            if artifact_id is None:
                return {
                    "ok": False,
                    "reason": "no_candidate_bundle",
                    "hint": (
                        "No visible prepared bundle candidate is available for "
                        "this group. Ask the table to seal or import a "
                        "prepared-to-run artifact package."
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
            if not self._artifact_satisfies_prepared_to_run(artifact, workspace):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                }
            source_prepared_bundle = {
                "artifactId": artifact.id,
                "sessionId": self._session_id_from_artifact(artifact),
                "path": self._artifact_path_value(artifact),
            }
        run_workspace = workspace.setdefault("runWorkspace", {})
        run_workspace["sourcePreparedBundle"] = source_prepared_bundle
        return {
            "ok": True,
            "sourcePreparedBundle": _model_visible_source_prepared_bundle(
                source_prepared_bundle,
            ),
        }

    def read_prepared_bundle_context(self, request: dict, workspace: dict) -> dict:
        artifact_id = self._prepared_bundle_artifact_id(request, workspace)
        if artifact_id is None:
            return {"ok": False, "reason": "missing_prepared_bundle"}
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
            if not self._artifact_satisfies_prepared_to_run(artifact, workspace):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                }
            artifact_path = self._artifact_path_value(artifact)
        try:
            prepared_context = self._read_prepared_zip_context(
                artifact_id,
                Path(artifact_path),
            )
        except (
            ArtifactPackageError,
            BadZipFile,
            OSError,
            KeyError,
        ) as exc:
            return {
                "ok": False,
                "reason": "unreadable_prepared_bundle",
                "artifactId": artifact_id,
                "error": str(exc),
            }
        run_workspace = workspace.setdefault("runWorkspace", {})
        run_workspace["preparedBundleContext"] = prepared_context
        return {
            "ok": True,
            "preparedBundleContext": _model_visible_prepared_bundle_context(
                prepared_context,
            ),
        }

    def read_relevant_scenario_slice(self, request: dict, workspace: dict) -> dict:
        run_workspace = workspace.get("runWorkspace")
        if not isinstance(run_workspace, dict):
            return {"ok": False, "reason": "missing_prepared_bundle_context"}
        prepared_context = run_workspace.get("preparedBundleContext")
        if not isinstance(prepared_context, dict):
            return {"ok": False, "reason": "missing_prepared_bundle_context"}

        ids = _requested_ids(request)
        if len(ids) > MAX_SCENARIO_SLICE_IDS:
            return {
                "ok": False,
                "reason": "too_many_requested_ids",
                "requestedIdCount": len(ids),
                "maxRequestedIds": MAX_SCENARIO_SLICE_IDS,
            }
        scenario = prepared_context.get("scenario")
        scenario_index = _scenario_items_by_id(scenario)
        items = []
        truncated_item_ids = []
        withheld_nested_item_ids = []
        for requested_id in ids:
            if requested_id not in scenario_index:
                continue
            bounded_item, truncated, withheld_ids = _bounded_scenario_item(
                scenario_index[requested_id],
            )
            items.append(bounded_item)
            if truncated:
                truncated_item_ids.append(requested_id)
            for withheld_id in withheld_ids:
                if withheld_id not in withheld_nested_item_ids:
                    withheld_nested_item_ids.append(withheld_id)
        slice_result = {
            "scenarioId": _scenario_id(prepared_context),
            "requestedIds": ids,
            "items": items,
        }
        if truncated_item_ids:
            slice_result["truncated"] = True
            slice_result["truncatedItemIds"] = truncated_item_ids
        if withheld_nested_item_ids:
            slice_result["withheldNestedItemIds"] = withheld_nested_item_ids
        return {
            "ok": True,
            "slice": slice_result,
        }

    def start_run_from_prepared_bundle(self, request: dict, workspace: dict) -> dict:
        group_id = self._group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        artifact_id = self._prepared_bundle_artifact_id(request, workspace)
        if artifact_id is None:
            return {"ok": False, "reason": "missing_prepared_bundle"}
        if self.artifact_root is None:
            return {"ok": False, "reason": "missing_artifact_root"}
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
            if not self._artifact_satisfies_prepared_to_run(artifact, workspace):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                }
            if artifact.kind == "artifact-package":
                artifact_path = self._artifact_path(artifact)
                try:
                    _validate_fixed_prepared_package_member_ids(artifact_path)
                except (ArtifactPackageError, BadZipFile, OSError, ValueError) as exc:
                    return {
                        "ok": False,
                        "reason": "unreadable_prepared_bundle",
                        "artifactId": artifact_id,
                        "error": str(exc),
                    }
            active_guard = _active_group_run_guard(
                session,
                group_id,
                replace_active=request.get("replaceActive") is True,
            )
            if active_guard is not None:
                return active_guard
            table = create_table(
                session,
                name=f"QQ Group {group_id}",
                prepared_bundle_artifact_id=artifact_id,
            )
            initial_run_artifact = register_initial_run_from_prepared_bundle(
                session=session,
                artifact_root=self.artifact_root,
                prepared_bundle_path=self._artifact_path(artifact),
                prepared_bundle_artifact_id=artifact_id,
            )
            run = create_run(
                session,
                table_id=table.id,
                current_run_artifact_id=initial_run_artifact.id,
            )
            upsert_napcat_binding(
                session,
                group_id=group_id,
                table_id=table.id,
                run_id=run.id,
            )
            for user_id, seat_key in self._prepare_seat_bindings(artifact.source).items():
                upsert_seat_binding(
                    session,
                    platform="napcat",
                    group_id=group_id,
                    table_id=table.id,
                    run_id=run.id,
                    user_id=user_id,
                    seat_key=seat_key,
                )
            active_run = {
                "tableId": table.id,
                "runId": run.id,
                "preparedBundleArtifactId": artifact_id,
                "currentRunArtifactId": initial_run_artifact.id,
                "currentRunArtifact": stage_artifact_payload(initial_run_artifact),
            }
        run_workspace = workspace.setdefault("runWorkspace", {})
        run_workspace["activeRun"] = active_run
        return {"ok": True, **active_run}

    def seal_campaign_wrapup(self, request: dict, workspace: dict) -> dict:
        group_id = self._group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        if self.artifact_root is None:
            return {"ok": False, "reason": "missing_artifact_root"}
        confirm_note = request.get("confirmNote")
        if not isinstance(confirm_note, str) or not confirm_note.strip():
            return {"ok": False, "reason": "missing_confirm_note"}
        camp = request.get("camp")
        validation_report = _validate_campaign_wrapup(camp)
        if validation_report["status"] != "valid":
            return {
                "ok": False,
                "reason": "camp_validation_failed",
                "errors": validation_report["errors"],
                "validationReport": validation_report,
            }
        source_error = self._validate_camp_against_source(camp, validation_report)
        if source_error is not None:
            return source_error
        active_run = _active_run_workspace(workspace)
        if active_run is None:
            return {"ok": False, "reason": "missing_active_run"}
        run_id = active_run["runId"]
        table_id = active_run["tableId"]
        prepared_bundle_artifact_id = active_run["preparedBundleArtifactId"]

        with session_scope(self.engine) as session:
            run = get_run(session, run_id)
            table = get_table(session, table_id)
            if run is None or table is None:
                return {"ok": False, "reason": "missing_active_run"}
            previous_camp = _latest_campaign_artifact_for_group(session, group_id)
            campaign_id = _campaign_id(camp)
            if previous_camp is not None:
                previous_campaign_id = _campaign_id_from_artifact(previous_camp)
                if (
                    previous_campaign_id is not None
                    and previous_campaign_id != campaign_id
                ):
                    return {
                        "ok": False,
                        "reason": "campaign_id_mismatch",
                        "expectedCampaignId": previous_campaign_id,
                        "actualCampaignId": campaign_id,
                    }
            prepared_artifact = get_artifact(session, prepared_bundle_artifact_id)
            runtime = {
                "groupId": group_id,
                "runId": run.id,
                "tableId": table.id,
                "preparedBundleArtifactId": prepared_bundle_artifact_id,
                "preparedManifest": (
                    prepared_artifact.manifest if prepared_artifact is not None else None
                ),
                "runArchiveRef": run.current_run_artifact_id,
                "confirmNote": confirm_note.strip(),
            }
            artifact = write_camp_package(
                session=session,
                artifact_root=self.artifact_root,
                camp=camp,
                runtime=runtime,
                previous_camp_artifact_id=(
                    previous_camp.id if previous_camp is not None else None
                ),
                validation_report=validation_report,
            )
            run.status = "concluded"
            table.status = "concluded"
            session.flush()
            artifact_id = artifact.id
            camp_version_chain = _camp_version_chain(session, artifact_id)
            artifact_payload = stage_artifact_payload(artifact)

        active_run["campaignWrapupArtifactId"] = artifact_id
        active_run["campaignWrapupArtifact"] = artifact_payload
        active_run["status"] = "concluded"
        return {
            "ok": True,
            "artifactId": artifact_id,
            "campVersionChain": camp_version_chain,
        }

    def _validate_camp_against_source(
        self,
        camp: dict,
        validation_report: dict,
    ) -> dict | None:
        # 本地结构校验只兜快速失败;真实契约(campaign.schema.json,含
        # additionalProperties)必须过技能源校验器,防 fake 掩盖类缺陷复发。
        if self.validation_bridge is None:
            return None
        source_result = self.validation_bridge.validate_json_payload(
            camp, schema="campaign"
        )
        passed = bool(source_result.get("ok"))
        checks = validation_report.setdefault("checks", [])
        checks.append(
            {
                "name": "campaign_schema_source",
                "status": "passed" if passed else "failed",
                "returncode": source_result.get("returncode"),
            }
        )
        if passed:
            return None
        validation_report["status"] = "invalid"
        errors = [
            {
                "path": "$",
                "message": (
                    "campaign schema validation failed against the skill source"
                ),
                "stdout": str(source_result.get("stdout") or "")[-2000:],
                "stderr": str(source_result.get("stderr") or "")[-2000:],
            }
        ]
        validation_report["errors"] = list(
            validation_report.get("errors") or []
        ) + errors
        return {
            "ok": False,
            "reason": "camp_validation_failed",
            "errors": errors,
            "validationReport": validation_report,
        }

    def _session_id_from_artifact(self, artifact) -> str | None:
        if artifact.kind == "artifact-package" and isinstance(artifact.manifest, dict):
            source = artifact.manifest.get("source")
            if isinstance(source, dict):
                session_id = source.get("sessionId")
                if isinstance(session_id, str):
                    return session_id
            return None
        return None

    def _artifact_satisfies_prepared_to_run(self, artifact, workspace: dict) -> bool:
        if artifact.kind != "artifact-package" or artifact.domain_type != "prepared-session":
            return False
        try:
            return package_satisfies_contract(
                ArtifactPackageReader(self._artifact_path(artifact)),
                PREPARED_SESSION_TO_RUN_V2,
                _package_audience_for_workspace(workspace),
            )
        except (OSError, BadZipFile, ValueError):
            return False

    def _artifact_root(self) -> Path:
        if self.artifact_root is not None:
            return Path(self.artifact_root)
        if self.engine.url.database is not None:
            return Path(self.engine.url.database).parent / "artifacts"
        return Path("artifacts")

    def _artifact_path(self, artifact) -> Path:
        return artifact_abs_path(artifact, self._artifact_root())

    def _artifact_path_value(self, artifact) -> str:
        if artifact.path.startswith("memory://"):
            return artifact.path
        return str(self._artifact_path(artifact))

    def _read_prepared_zip_context(self, artifact_id: str, path: Path) -> dict:
        with ZipFile(path, "r") as archive:
            names = set(archive.namelist())
            if "package.json" in names:
                return self._read_prepared_package_context(artifact_id, path)
            raise KeyError("package.json")

    def _read_prepared_package_context(self, artifact_id: str, path: Path) -> dict:
        reader = ArtifactPackageReader(path)
        audience = _package_audience_for_workspace({})
        manifest_obj = reader.manifest()
        manifest = manifest_obj.to_json_dict()
        _validate_fixed_prepared_package_member_ids(path, reader=reader)
        capabilities = manifest_obj.capabilities
        context = {
            "artifactId": artifact_id,
            "manifest": manifest,
            "session": reader.read_member(
                prepared_session_member_id(capabilities, "session"),
                audience,
            ).json,
            "scenario": reader.read_member(
                prepared_session_member_id(capabilities, "scenario"),
                audience,
            ).json,
            "liveSave": reader.read_member(
                prepared_session_member_id(capabilities, "run_gm"),
                audience,
            ).json,
        }
        return context

    def _group_id(self, workspace: dict) -> str | None:
        runtime_context = workspace.get("_runtimeContext")
        if not isinstance(runtime_context, dict):
            return None
        if runtime_context.get("scope") != "group":
            return None
        group_id = runtime_context.get("groupId")
        return group_id.strip() if isinstance(group_id, str) and group_id.strip() else None

    def _prepared_bundle_artifact_id(self, request: dict, workspace: dict) -> str | None:
        artifact_id = request.get("artifactId")
        if isinstance(artifact_id, str) and artifact_id.strip():
            return artifact_id.strip()
        run_workspace = workspace.get("runWorkspace")
        if not isinstance(run_workspace, dict):
            return None
        source = run_workspace.get("sourcePreparedBundle")
        if not isinstance(source, dict):
            return None
        artifact_id = source.get("artifactId")
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None

    def _default_candidate_artifact_id(self, workspace: dict) -> str | None:
        candidate_workspace = dict(workspace)
        runtime_context = dict(candidate_workspace.get("_runtimeContext") or {})
        runtime_context["caller"] = "service"
        candidate_workspace["_runtimeContext"] = runtime_context
        result = StageMaterialTools(
            self.engine,
            artifact_root=self._artifact_root(),
        ).list_artifact_candidates(
            {"contract": "prepared-to-run", "limit": 1},
            candidate_workspace,
        )
        if result.get("ok") is not True:
            return None
        candidates = result.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return None
        artifact_id = candidates[0].get("artifactId") if isinstance(candidates[0], dict) else None
        return artifact_id.strip() if isinstance(artifact_id, str) and artifact_id.strip() else None

    def _prepare_seat_bindings(self, source: dict | None) -> dict[str, str]:
        if not isinstance(source, dict):
            return {}
        bindings = source.get("prepareSeatBindings")
        if not isinstance(bindings, dict):
            return {}
        return {
            str(user_id): str(seat_key)
            for user_id, seat_key in bindings.items()
            if str(user_id).strip() and str(seat_key).strip()
        }


def _validate_campaign_wrapup(camp) -> dict:
    errors = []
    if not isinstance(camp, dict):
        errors.append({"path": "$", "message": "camp must be an object"})
    else:
        required = {
            "meta": dict,
            "worldState": dict,
            "party": list,
            "scenarioLog": list,
            "standingConfig": dict,
        }
        for key, expected_type in required.items():
            value = camp.get(key)
            if not isinstance(value, expected_type):
                errors.append(
                    {
                        "path": key,
                        "message": f"{key} must be {expected_type.__name__}",
                    }
                )
        meta = camp.get("meta")
        if isinstance(meta, dict):
            if not isinstance(meta.get("campaignId"), str) or not meta[
                "campaignId"
            ].strip():
                errors.append(
                    {
                        "path": "meta.campaignId",
                        "message": "meta.campaignId must be a non-empty string",
                    }
                )
            if not isinstance(meta.get("schemaVersion"), str):
                errors.append(
                    {
                        "path": "meta.schemaVersion",
                        "message": "meta.schemaVersion must be a string",
                    }
                )
        world_state = camp.get("worldState")
        if isinstance(world_state, dict):
            if not isinstance(world_state.get("basePins"), list):
                errors.append(
                    {
                        "path": "worldState.basePins",
                        "message": "worldState.basePins must be a list",
                    }
                )
            if not isinstance(world_state.get("overlay"), dict):
                errors.append(
                    {
                        "path": "worldState.overlay",
                        "message": "worldState.overlay must be an object",
                    }
                )
    if errors:
        return {
            "status": "invalid",
            "schema": "campaign",
            "checks": [
                {
                    "name": "campaign_schema",
                    "status": "failed",
                    "errors": errors,
                }
            ],
            "errors": errors,
        }
    return {
        "status": "valid",
        "schema": "campaign",
        "checks": [{"name": "campaign_schema", "status": "passed"}],
        "errors": [],
    }


def _active_run_workspace(workspace: dict) -> dict | None:
    run_workspace = workspace.get("runWorkspace")
    if not isinstance(run_workspace, dict):
        return None
    active_run = run_workspace.get("activeRun")
    if not isinstance(active_run, dict):
        return None
    required = ("tableId", "runId", "preparedBundleArtifactId")
    if not all(isinstance(active_run.get(key), str) and active_run[key] for key in required):
        return None
    return active_run


def _active_group_run_guard(
    session,
    group_id: str,
    *,
    replace_active: bool,
) -> dict | None:
    binding = get_napcat_binding_by_group(session, group_id)
    if binding is None:
        return None
    run = get_run(session, binding.run_id)
    if run is None or run.status == "concluded":
        return None
    if replace_active:
        return None
    return {
        "ok": False,
        "reason": "run_already_active",
        "activeRunId": run.id,
        "activeTableId": binding.table_id,
        "hint": "Pass replaceActive only after the table explicitly confirms switching runs.",
    }


def _latest_campaign_artifact_for_group(
    session,
    group_id: str,
) -> ArtifactRecord | None:
    records = [
        record
        for record in session.scalars(
            select(ArtifactRecord).where(
                ArtifactRecord.kind == "artifact-package",
                ArtifactRecord.domain_type == "campaign",
            )
        )
        if isinstance(record.source, dict) and record.source.get("groupId") == group_id
    ]
    if not records:
        return None
    records.sort(key=lambda record: record.created_at, reverse=True)
    return records[0]


def _campaign_id_from_artifact(record: ArtifactRecord) -> str | None:
    source = record.source if isinstance(record.source, dict) else {}
    if isinstance(source.get("campaignId"), str):
        return source["campaignId"]
    manifest = record.manifest if isinstance(record.manifest, dict) else {}
    manifest_source = manifest.get("source")
    if isinstance(manifest_source, dict) and isinstance(
        manifest_source.get("campaignId"),
        str,
    ):
        return manifest_source["campaignId"]
    return None


def _campaign_id(camp: dict) -> str:
    meta = camp.get("meta") if isinstance(camp, dict) else None
    if isinstance(meta, dict) and isinstance(meta.get("campaignId"), str):
        return meta["campaignId"].strip()
    return ""


def _camp_version_chain(session, artifact_id: str) -> list[str]:
    chain = []
    current_id = artifact_id
    seen = set()
    while current_id and current_id not in seen:
        seen.add(current_id)
        record = session.get(ArtifactRecord, current_id)
        if record is None or record.domain_type != "campaign":
            break
        chain.append(record.id)
        source = record.source if isinstance(record.source, dict) else {}
        previous_id = source.get("sourceArtifactId")
        current_id = previous_id if isinstance(previous_id, str) else ""
    return list(reversed(chain))


def _model_visible_source_prepared_bundle(source_prepared_bundle: dict) -> dict:
    return {
        key: value
        for key, value in source_prepared_bundle.items()
        if key != "path"
    }


def _package_audience_for_workspace(workspace: dict) -> AudienceContext:
    group_id = None
    runtime_context = workspace.get("_runtimeContext")
    if isinstance(runtime_context, dict):
        raw_group_id = runtime_context.get("groupId")
        if isinstance(raw_group_id, str) and raw_group_id.strip():
            group_id = raw_group_id.strip()
    return AudienceContext(
        group_id=group_id or "run",
        roles=frozenset({"group", "gm", "audit"}),
    )


def _validate_fixed_prepared_package_member_ids(
    path: str | Path,
    *,
    reader: ArtifactPackageReader | None = None,
) -> None:
    reader = reader or ArtifactPackageReader(path)
    audience = _package_audience_for_workspace({})
    capabilities = reader.manifest().capabilities
    member_ids = {member.id for member in reader.all_members()}
    required_member_ids = tuple(
        prepared_session_member_id(capabilities, key)
        for key in ("session", "scenario", "run_public", "run_gm")
    )
    missing_member_ids = [
        member_id for member_id in required_member_ids if member_id not in member_ids
    ]
    if missing_member_ids:
        raise ArtifactPackageError(
            reason="artifact_members_invalid",
            detail=(
                "prepared-session package is missing required fixed member ids: "
                f"{', '.join(missing_member_ids)}"
            ),
        )
    read_results = {
        member_id: reader.read_member(member_id, audience)
        for member_id in required_member_ids
    }
    for member_id in (
        prepared_session_member_id(capabilities, "session"),
        prepared_session_member_id(capabilities, "run_gm"),
    ):
        if not isinstance(read_results[member_id].json, dict):
            raise ArtifactPackageError(
                reason="artifact_members_invalid",
                detail=f"prepared-session member {member_id!r} must be a JSON object",
            )


def _model_visible_prepared_bundle_context(prepared_context: dict) -> dict:
    omitted_keys = []
    visible = {
        "artifactId": prepared_context.get("artifactId"),
        "manifest": _compact_manifest(prepared_context.get("manifest")),
        "session": _compact_session(
            prepared_context.get("session"),
            omitted_keys,
        ),
    }
    if "liveSave" in prepared_context:
        visible["liveSave"] = _compact_live_save(
            prepared_context.get("liveSave"),
            omitted_keys,
        )
    if "scenario" in prepared_context:
        omitted_keys.append("scenario")
    if omitted_keys:
        visible["truncated"] = True
        visible["omittedKeys"] = omitted_keys
    return visible


def _compact_manifest(value) -> dict:
    if not isinstance(value, dict):
        return {}
    compact = {}
    for key in (
        "artifactFormatVersion",
        "packageKind",
        "domainType",
        "bundleType",
        "schemaVersion",
        "primaryMemberId",
        "scenarioId",
        "sessionId",
        "producedBy",
        "handoffTo",
    ):
        item = value.get(key)
        if isinstance(item, str):
            compact[key] = item
    stage = value.get("stage")
    if isinstance(stage, dict):
        compact_stage = {
            key: item
            for key, item in stage.items()
            if key in {"producedBy", "handoffTo"} and isinstance(item, str)
        }
        if compact_stage:
            compact["stage"] = compact_stage
    for key in ("primary", "carriedScenario", "liveSave"):
        item = value.get(key)
        if not isinstance(item, dict):
            continue
        entry = {}
        role = item.get("role")
        file_name = item.get("file")
        if isinstance(role, str):
            entry["role"] = role
        if isinstance(file_name, str):
            entry["file"] = file_name
        if entry:
            compact[key] = entry
    return compact


def _compact_session(value, omitted_keys: list[str]) -> dict:
    if not isinstance(value, dict):
        return {}
    compact = {}
    meta = value.get("meta")
    if isinstance(meta, dict):
        compact["meta"] = {
            key: item
            for key, item in meta.items()
            if key in {"scenarioId", "schemaVersion", "sessionId"}
            and isinstance(item, str)
        }
    seats = value.get("seats")
    if isinstance(seats, list):
        compact["seatCount"] = len(seats)
        compact["seats"] = [
            {
                key: seat[key]
                for key in ("seatId", "pcId")
                if isinstance(seat, dict) and isinstance(seat.get(key), str)
            }
            for seat in seats[:MAX_SCENARIO_SLICE_IDS]
            if isinstance(seat, dict)
        ]
        if len(seats) > MAX_SCENARIO_SLICE_IDS:
            omitted_keys.append("session.seats")
    player_characters = value.get("playerCharacters")
    if isinstance(player_characters, list):
        compact["playerCharacterCount"] = len(player_characters)
        omitted_keys.append("session.playerCharacters")
    safety = value.get("safety")
    if isinstance(safety, dict):
        compact["safety"] = {
            key: safety[key]
            for key in ("stopSignal",)
            if isinstance(safety.get(key), str)
        }
    selected_difficulty = value.get("selectedDifficulty")
    if isinstance(selected_difficulty, str):
        compact["selectedDifficulty"] = selected_difficulty
    for key in value:
        if key not in {
            "meta",
            "seats",
            "playerCharacters",
            "safety",
            "selectedDifficulty",
            "selectedOptionalRules",
        }:
            omitted_key = f"session.{key}"
            if omitted_key not in omitted_keys:
                omitted_keys.append(omitted_key)
    return compact


def _compact_live_save(value, omitted_keys: list[str]) -> dict:
    if not isinstance(value, dict):
        return {}
    compact = {}
    active_scenario = value.get("activeScenario")
    if isinstance(active_scenario, dict):
        compact["activeScenario"] = {
            key: item
            for key, item in active_scenario.items()
            if key in {"scenarioId", "scenarioRef", "sessionRef"}
            and isinstance(item, str)
        }
    position = value.get("position")
    if isinstance(position, dict):
        compact["position"] = {
            key: item
            for key, item in position.items()
            if key in {"scene", "location"} and isinstance(item, str)
        }
    session_log = value.get("sessionLog")
    if isinstance(session_log, list):
        compact["sessionLogCount"] = len(session_log)
        omitted_keys.append("liveSave.sessionLog")
    content_extensions = value.get("contentExtensions")
    if isinstance(content_extensions, (dict, list)):
        omitted_keys.append("liveSave.contentExtensions")
    for key in value:
        if key not in {
            "activeScenario",
            "position",
            "sessionLog",
            "contentExtensions",
            "meta",
        }:
            omitted_key = f"liveSave.{key}"
            if omitted_key not in omitted_keys:
                omitted_keys.append(omitted_key)
    return compact


def _requested_ids(request: dict) -> list[str]:
    raw_ids = request.get("ids")
    if raw_ids is None:
        raw_ids = request.get("requestedIds")
    if not isinstance(raw_ids, list):
        return []
    ids: list[str] = []
    for value in raw_ids:
        if not isinstance(value, str):
            continue
        requested_id = value.strip()
        if requested_id and requested_id not in ids:
            ids.append(requested_id)
    return ids


def _scenario_items_by_id(value) -> dict[str, dict]:
    items: dict[str, dict] = {}

    def visit(candidate) -> None:
        if isinstance(candidate, dict):
            candidate_id = candidate.get("id")
            if (
                isinstance(candidate_id, str)
                and candidate_id.strip()
                and candidate_id.strip() not in items
            ):
                items[candidate_id.strip()] = candidate
            for child in candidate.values():
                visit(child)
        elif isinstance(candidate, list):
            for child in candidate:
                visit(child)

    visit(value)
    return items


def _bounded_scenario_item(item: dict) -> tuple[dict, bool, list[str]]:
    bounded, truncated, withheld_ids = _bounded_json_value(item, depth=0)
    if not isinstance(bounded, dict):
        item_id = item.get("id")
        bounded = {"id": item_id} if isinstance(item_id, str) else {}
        truncated = True
    item_id = item.get("id")
    if isinstance(item_id, str):
        bounded["id"] = item_id
    if truncated:
        bounded["_truncated"] = True
    return bounded, truncated, withheld_ids


def _bounded_json_value(value, depth: int) -> tuple[object, bool, list[str]]:
    if depth >= _SCENARIO_SLICE_MAX_DEPTH:
        if isinstance(value, dict):
            preserved_id = value.get("id")
            if isinstance(preserved_id, str):
                return {"id": preserved_id, "_truncated": True}, True, []
            return {"_truncated": True}, True, []
        if isinstance(value, list):
            return [], bool(value), []
    if isinstance(value, dict):
        value_id = value.get("id")
        if depth > 0 and isinstance(value_id, str) and value_id.strip():
            return {"id": value_id.strip(), "_refOnly": True}, True, [value_id.strip()]
        bounded = {}
        truncated = False
        withheld_ids = []
        keys = list(value.keys())
        ordered_keys = (
            ["id"] if "id" in value else []
        ) + [key for key in keys if key != "id"]
        for key in ordered_keys[:_SCENARIO_SLICE_MAX_DICT_FIELDS]:
            child, child_truncated, child_withheld_ids = _bounded_json_value(
                value[key],
                depth + 1,
            )
            bounded[key] = child
            truncated = truncated or child_truncated
            for withheld_id in child_withheld_ids:
                if withheld_id not in withheld_ids:
                    withheld_ids.append(withheld_id)
        if len(ordered_keys) > _SCENARIO_SLICE_MAX_DICT_FIELDS:
            truncated = True
        return bounded, truncated, withheld_ids
    if isinstance(value, list):
        bounded_items = []
        truncated = len(value) > _SCENARIO_SLICE_MAX_LIST_ITEMS
        withheld_ids = []
        for child in value[:_SCENARIO_SLICE_MAX_LIST_ITEMS]:
            bounded_child, child_truncated, child_withheld_ids = _bounded_json_value(
                child,
                depth + 1,
            )
            bounded_items.append(bounded_child)
            truncated = truncated or child_truncated
            for withheld_id in child_withheld_ids:
                if withheld_id not in withheld_ids:
                    withheld_ids.append(withheld_id)
        return bounded_items, truncated, withheld_ids
    if isinstance(value, str) and len(value) > _SCENARIO_SLICE_MAX_STRING_LENGTH:
        return value[:_SCENARIO_SLICE_MAX_STRING_LENGTH], True, []
    return value, False, []


def _scenario_id(prepared_context: dict) -> str | None:
    manifest = prepared_context.get("manifest")
    if isinstance(manifest, dict) and isinstance(manifest.get("scenarioId"), str):
        return manifest["scenarioId"]
    scenario = prepared_context.get("scenario")
    if isinstance(scenario, dict):
        meta = scenario.get("meta")
        if isinstance(meta, dict) and isinstance(meta.get("scenarioId"), str):
            return meta["scenarioId"]
    return None
