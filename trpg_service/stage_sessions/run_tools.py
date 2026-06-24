from dataclasses import dataclass
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    PREPARED_TO_RUN,
    artifact_satisfies_bundle_contract,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    create_run,
    create_table,
    get_artifact,
    upsert_seat_binding,
    upsert_napcat_binding,
)
from trpg_service.storage.run_artifacts import register_initial_run_from_prepared_bundle
from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace

MAX_SCENARIO_SLICE_IDS = 20
_SCENARIO_SLICE_MAX_DEPTH = 4
_SCENARIO_SLICE_MAX_DICT_FIELDS = 12
_SCENARIO_SLICE_MAX_LIST_ITEMS = 3
_SCENARIO_SLICE_MAX_STRING_LENGTH = 120


@dataclass
class RunStageTools:
    engine: Engine
    artifact_root: Path | None = None

    def tool_handlers(self) -> dict:
        return {
            "select_prepared_bundle": self.select_prepared_bundle,
            "read_prepared_bundle_context": self.read_prepared_bundle_context,
            "read_relevant_scenario_slice": self.read_relevant_scenario_slice,
            "start_run_from_prepared_bundle": self.start_run_from_prepared_bundle,
        }

    def select_prepared_bundle(self, request: dict, workspace: dict) -> dict:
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
            if not artifact_satisfies_bundle_contract(artifact, PREPARED_TO_RUN):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "bundleStatus": artifact.bundle_status,
                }
            source_prepared_bundle = {
                "artifactId": artifact.id,
                "sessionId": self._session_id_from_manifest(artifact.bundle_manifest),
                "path": artifact.path,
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
            if not artifact_visible_to_workspace(artifact.source, workspace):
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if not artifact_satisfies_bundle_contract(artifact, PREPARED_TO_RUN):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "bundleStatus": artifact.bundle_status,
                }
            artifact_path = artifact.path
        try:
            prepared_context = self._read_prepared_zip_context(
                artifact_id,
                Path(artifact_path),
            )
        except (BadZipFile, OSError, KeyError, json.JSONDecodeError) as exc:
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
        for requested_id in ids:
            if requested_id not in scenario_index:
                continue
            bounded_item, truncated = _bounded_scenario_item(
                scenario_index[requested_id],
            )
            items.append(bounded_item)
            if truncated:
                truncated_item_ids.append(requested_id)
        slice_result = {
            "scenarioId": _scenario_id(prepared_context),
            "requestedIds": ids,
            "items": items,
        }
        if truncated_item_ids:
            slice_result["truncated"] = True
            slice_result["truncatedItemIds"] = truncated_item_ids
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
            if not artifact_visible_to_workspace(artifact.source, workspace):
                return {
                    "ok": False,
                    "reason": "artifact_not_found",
                    "artifactId": artifact_id,
                }
            if not artifact_satisfies_bundle_contract(artifact, PREPARED_TO_RUN):
                return {
                    "ok": False,
                    "reason": "invalid_prepared_bundle",
                    "artifactId": artifact_id,
                    "kind": artifact.kind,
                    "bundleStatus": artifact.bundle_status,
                }
            table = create_table(
                session,
                name=f"QQ Group {group_id}",
                prepared_bundle_artifact_id=artifact_id,
            )
            initial_run_artifact = register_initial_run_from_prepared_bundle(
                session=session,
                artifact_root=self.artifact_root,
                prepared_bundle_path=artifact.path,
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
            }
        run_workspace = workspace.setdefault("runWorkspace", {})
        run_workspace["activeRun"] = active_run
        return {"ok": True, **active_run}

    def _session_id_from_manifest(self, manifest: dict | None) -> str | None:
        if not isinstance(manifest, dict):
            return None
        session_id = manifest.get("sessionId")
        return session_id if isinstance(session_id, str) else None

    def _read_prepared_zip_context(self, artifact_id: str, path: Path) -> dict:
        with ZipFile(path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            primary_file = self._manifest_file(manifest, "primary")
            scenario_file = self._manifest_file(manifest, "carriedScenario")
            live_save_file = self._manifest_file(manifest, "liveSave")
            session_doc = json.loads(archive.read(primary_file).decode("utf-8"))
            scenario_doc = (
                json.loads(archive.read(scenario_file).decode("utf-8"))
                if scenario_file
                else None
            )
            live_save = (
                json.loads(archive.read(live_save_file).decode("utf-8"))
                if live_save_file
                else None
            )
        context = {
            "artifactId": artifact_id,
            "manifest": manifest,
            "session": session_doc,
        }
        if scenario_doc is not None:
            context["scenario"] = scenario_doc
        if live_save is not None:
            context["liveSave"] = live_save
        return context

    def _manifest_file(self, manifest: dict, key: str) -> str | None:
        entry = manifest.get(key)
        if not isinstance(entry, dict):
            return None
        file_name = entry.get("file")
        return file_name if isinstance(file_name, str) and file_name.strip() else None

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


def _model_visible_source_prepared_bundle(source_prepared_bundle: dict) -> dict:
    return {
        key: value
        for key, value in source_prepared_bundle.items()
        if key != "path"
    }


def _model_visible_prepared_bundle_context(prepared_context: dict) -> dict:
    return {
        key: value
        for key, value in prepared_context.items()
        if key != "scenario"
    }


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


def _bounded_scenario_item(item: dict) -> tuple[dict, bool]:
    bounded, truncated = _bounded_json_value(item, depth=0)
    if not isinstance(bounded, dict):
        item_id = item.get("id")
        bounded = {"id": item_id} if isinstance(item_id, str) else {}
        truncated = True
    item_id = item.get("id")
    if isinstance(item_id, str):
        bounded["id"] = item_id
    if truncated:
        bounded["_truncated"] = True
    return bounded, truncated


def _bounded_json_value(value, depth: int) -> tuple[object, bool]:
    if depth >= _SCENARIO_SLICE_MAX_DEPTH:
        if isinstance(value, dict):
            preserved_id = value.get("id")
            if isinstance(preserved_id, str):
                return {"id": preserved_id, "_truncated": True}, True
            return {"_truncated": True}, True
        if isinstance(value, list):
            return [], bool(value)
    if isinstance(value, dict):
        bounded = {}
        truncated = False
        keys = list(value.keys())
        ordered_keys = (
            ["id"] if "id" in value else []
        ) + [key for key in keys if key != "id"]
        for key in ordered_keys[:_SCENARIO_SLICE_MAX_DICT_FIELDS]:
            child, child_truncated = _bounded_json_value(value[key], depth + 1)
            bounded[key] = child
            truncated = truncated or child_truncated
        if len(ordered_keys) > _SCENARIO_SLICE_MAX_DICT_FIELDS:
            truncated = True
        return bounded, truncated
    if isinstance(value, list):
        bounded_items = []
        truncated = len(value) > _SCENARIO_SLICE_MAX_LIST_ITEMS
        for child in value[:_SCENARIO_SLICE_MAX_LIST_ITEMS]:
            bounded_child, child_truncated = _bounded_json_value(child, depth + 1)
            bounded_items.append(bounded_child)
            truncated = truncated or child_truncated
        return bounded_items, truncated
    if isinstance(value, str) and len(value) > _SCENARIO_SLICE_MAX_STRING_LENGTH:
        return value[:_SCENARIO_SLICE_MAX_STRING_LENGTH], True
    return value, False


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
