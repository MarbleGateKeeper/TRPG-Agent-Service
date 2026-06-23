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


@dataclass
class RunStageTools:
    engine: Engine
    artifact_root: Path | None = None

    def tool_handlers(self) -> dict:
        return {
            "select_prepared_bundle": self.select_prepared_bundle,
            "read_prepared_bundle_context": self.read_prepared_bundle_context,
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
        return {"ok": True, "preparedBundleContext": prepared_context}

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
            live_save_file = self._manifest_file(manifest, "liveSave")
            session_doc = json.loads(archive.read(primary_file).decode("utf-8"))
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
