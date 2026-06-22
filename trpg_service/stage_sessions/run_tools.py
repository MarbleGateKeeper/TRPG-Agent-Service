from dataclasses import dataclass

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    PREPARED_TO_RUN,
    artifact_satisfies_bundle_contract,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact


@dataclass
class RunStageTools:
    engine: Engine

    def tool_handlers(self) -> dict:
        return {
            "select_prepared_bundle": self.select_prepared_bundle,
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
            "sourcePreparedBundle": source_prepared_bundle,
        }

    def _session_id_from_manifest(self, manifest: dict | None) -> str | None:
        if not isinstance(manifest, dict):
            return None
        session_id = manifest.get("sessionId")
        return session_id if isinstance(session_id, str) else None
