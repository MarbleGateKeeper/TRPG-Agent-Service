from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
from zipfile import is_zipfile

from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_api import (
    upload_group_file_action,
    upload_private_file_action,
)
from trpg_service.stage_sessions.artifact_visibility import (
    artifact_visible_to_workspace,
    runtime_group_id,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.public_variant_assembly import write_public_variant
from trpg_service.storage.repositories import get_artifact

_CONFIRMATION_DECISIONS = {"accepted", "confirmed", "yes", "y", "确认", "同意", "可以"}
_UPLOAD_READY_STATUSES = frozenset({"confirmed", "upload_failed"})
_PRIVATE_UPLOAD_READY_STATUSES = _UPLOAD_READY_STATUSES | frozenset({"uploaded"})
_PRIVATE_UPLOAD_UNSUPPORTED_HINT = (
    "NapCat does not appear to support upload_private_file in this deployment; "
    "export the full package through an administrator-managed channel."
)


@dataclass
class ArtifactDeliveryTools(ToolDefinitionProviderMixin):
    engine: Engine | None
    broker: object
    artifact_root: Path | None = None

    def _tool_handlers(self) -> dict:
        return {
            "propose_artifact_delivery": self.propose_artifact_delivery,
            "record_artifact_delivery_confirmation": (
                self.record_artifact_delivery_confirmation
            ),
            "commit_artifact_group_upload": self.commit_artifact_group_upload,
            "commit_artifact_private_upload": self.commit_artifact_private_upload,
            "read_artifact_delivery_status": self.read_artifact_delivery_status,
        }

    def propose_artifact_delivery(self, request: dict, workspace: dict) -> dict:
        group_id = runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        artifact_id = _clean_string(request.get("artifactId"))
        if artifact_id is None:
            return {"ok": False, "reason": "missing_artifact_id"}
        artifact = self._artifact_lookup(artifact_id, workspace)
        if artifact is None:
            return {
                "ok": False,
                "reason": "artifact_not_found",
                "artifactId": artifact_id,
            }
        artifact_path = self._artifact_path(artifact)
        filename = _clean_string(request.get("filename")) or artifact_path.name
        proposal = {
            "id": f"del_{uuid4().hex}",
            "artifactId": artifact.id,
            "artifactKind": artifact.kind,
            "packageFormatVersion": artifact.package_format_version,
            "packageKind": artifact.package_kind,
            "domainType": artifact.domain_type,
            "stageProducedBy": artifact.stage_produced_by,
            "stageHandoffTo": artifact.stage_handoff_to,
            "primaryMemberId": artifact.primary_member_id,
            "groupId": group_id,
            "filename": filename,
            "path": artifact.path,
            "sha256": artifact.sha256,
            "sizeBytes": artifact.size_bytes,
            "manifestSummary": _artifact_manifest_summary(artifact),
            "status": "proposed",
            "attempts": 0,
            "proposedByUserId": _runtime_user_id(workspace),
            "proposedFromEventId": _runtime_event_id(workspace),
            "confirmationEventIds": [],
            "confirmedByUserId": None,
            "uploadResult": None,
        }
        _proposal_store(workspace)[proposal["id"]] = proposal
        return {"ok": True, "proposal": _public_proposal(proposal)}

    def record_artifact_delivery_confirmation(
        self,
        request: dict,
        workspace: dict,
    ) -> dict:
        proposal_id = _clean_string(request.get("proposalId"))
        proposal = _find_proposal(workspace, proposal_id)
        if proposal is None:
            return _missing_proposal(proposal_id)
        terminal_reason = _terminal_confirmation_error(proposal)
        if terminal_reason is not None:
            return {
                "ok": False,
                "reason": terminal_reason,
                "proposalId": proposal_id,
            }
        event_id = _runtime_event_id(workspace)
        if event_id is None:
            return {
                "ok": False,
                "reason": "missing_confirmation_event",
                "proposalId": proposal_id,
            }
        if event_id == _clean_string(proposal.get("proposedFromEventId")):
            return {
                "ok": False,
                "reason": "confirmation_requires_later_event",
                "proposalId": proposal_id,
                "eventId": event_id,
            }
        if event_id is not None and event_id not in proposal["confirmationEventIds"]:
            proposal["confirmationEventIds"].append(event_id)
        decision = _clean_string(request.get("decision"))
        if decision is not None and decision.casefold() in _CONFIRMATION_DECISIONS:
            proposal["status"] = "confirmed"
            proposal["confirmedByUserId"] = _runtime_user_id(workspace)
        else:
            proposal["status"] = "declined"
            proposal["confirmedByUserId"] = None
        return {"ok": True, "proposal": _public_proposal(proposal)}

    async def commit_artifact_group_upload(self, request: dict, workspace: dict) -> dict:
        group_id = runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        proposal_id = _clean_string(request.get("proposalId"))
        proposal = _find_proposal(workspace, proposal_id)
        if proposal is None:
            return _missing_proposal(proposal_id)
        proposal_group_id = _clean_string(proposal.get("groupId"))
        if proposal_group_id != group_id:
            return {
                "ok": False,
                "reason": "delivery_group_mismatch",
                "proposalGroupId": proposal_group_id,
                "currentGroupId": group_id,
            }
        upload_error = _upload_readiness_error(proposal)
        if upload_error is not None:
            return upload_error
        artifact = self._artifact_lookup(proposal["artifactId"], workspace)
        if artifact is None:
            return {
                "ok": False,
                "reason": "artifact_not_found",
                "artifactId": proposal["artifactId"],
            }
        if _artifact_snapshot_changed(proposal, artifact):
            proposal["status"] = "stale"
            return {
                "ok": False,
                "reason": "artifact_snapshot_changed",
                "proposal": _public_proposal(proposal),
            }
        folder = _clean_string(request.get("folder")) or "/"
        artifact = self._public_upload_artifact(artifact)
        artifact_path = self._artifact_path(artifact)
        upload_name = proposal["filename"]
        if artifact.id != proposal["artifactId"]:
            upload_name = artifact_path.name
            proposal["deliveredVariant"] = "public"
            proposal["deliveredArtifactId"] = artifact.id
        else:
            proposal.pop("deliveredVariant", None)
            proposal.pop("deliveredArtifactId", None)
        action = upload_group_file_action(
            group_id,
            str(artifact_path),
            upload_name,
            folder,
        )
        _increment_attempts(proposal)
        response = await self.broker.call(
            action,
            timeout_sec=60,
        )
        public_upload = _public_upload_result(response, str(artifact_path), action["action"])
        proposal["uploadResult"] = public_upload
        proposal["status"] = "uploaded" if response.get("ok") else "upload_failed"
        return {"ok": bool(response.get("ok")), "proposal": _public_proposal(proposal)}

    async def commit_artifact_private_upload(
        self,
        request: dict,
        workspace: dict,
    ) -> dict:
        group_id = runtime_group_id(workspace)
        if group_id is None:
            return {"ok": False, "reason": "missing_group_context"}
        proposal_id = _clean_string(request.get("proposalId"))
        proposal = _find_proposal(workspace, proposal_id)
        if proposal is None:
            return _missing_proposal(proposal_id)
        proposal_group_id = _clean_string(proposal.get("groupId"))
        if proposal_group_id != group_id:
            return {
                "ok": False,
                "reason": "delivery_group_mismatch",
                "proposalGroupId": proposal_group_id,
                "currentGroupId": group_id,
            }
        upload_error = _upload_readiness_error(
            proposal,
            ready_statuses=_PRIVATE_UPLOAD_READY_STATUSES,
        )
        if upload_error is not None:
            return upload_error
        user_id = _clean_user_id(request.get("userId"))
        if not _private_upload_user_authorized(proposal, user_id):
            return {
                "ok": False,
                "reason": "private_upload_user_not_authorized",
                "proposalId": proposal_id,
            }
        artifact = self._artifact_lookup(proposal["artifactId"], workspace)
        if artifact is None:
            return {
                "ok": False,
                "reason": "artifact_not_found",
                "artifactId": proposal["artifactId"],
            }
        if _artifact_snapshot_changed(proposal, artifact):
            proposal["status"] = "stale"
            return {
                "ok": False,
                "reason": "artifact_snapshot_changed",
                "proposal": _public_proposal(proposal),
            }
        artifact_path = self._artifact_path(artifact)
        action = upload_private_file_action(user_id, str(artifact_path), artifact_path.name)
        _increment_attempts(proposal)
        response = await self.broker.call(action, timeout_sec=60)
        public_upload = _public_upload_result(response, str(artifact_path), action["action"])
        proposal["uploadResult"] = public_upload
        proposal["status"] = "uploaded_private" if response.get("ok") else "upload_failed"
        result = {
            "ok": bool(response.get("ok")),
            "proposal": _public_proposal(proposal),
        }
        if not response.get("ok") and _response_indicates_unsupported_private_upload(
            response
        ):
            result["reason"] = "private_upload_unsupported"
            result["hint"] = _PRIVATE_UPLOAD_UNSUPPORTED_HINT
        return result

    def read_artifact_delivery_status(self, request: dict, workspace: dict) -> dict:
        proposal_id = _clean_string(request.get("proposalId"))
        proposal = _find_proposal(workspace, proposal_id)
        if proposal is None:
            return _missing_proposal(proposal_id)
        return {"ok": True, "proposal": _public_proposal(proposal)}

    def _artifact_lookup(self, artifact_id: str, workspace: dict):
        if self.engine is None:
            return None
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return None
            if not artifact_visible_to_workspace(artifact, workspace):
                return None
            session.expunge(artifact)
            return artifact

    def _artifact_path(self, artifact) -> Path:
        return artifact_abs_path(artifact, _artifact_root(self.engine, self.artifact_root))

    def _public_upload_artifact(self, artifact):
        artifact_path = self._artifact_path(artifact)
        if (
            self.engine is None
            or artifact.kind != "artifact-package"
            or not is_zipfile(artifact_path)
        ):
            return artifact
        return write_public_variant(
            self.engine,
            _artifact_root(self.engine, self.artifact_root),
            artifact,
        )


def _proposal_store(workspace: dict) -> dict:
    store = workspace.setdefault("artifactDeliveryProposals", {})
    if isinstance(store, dict):
        return store
    workspace["artifactDeliveryProposals"] = {}
    return workspace["artifactDeliveryProposals"]


def _artifact_root(engine: Engine | None, artifact_root: Path | None) -> Path:
    if artifact_root is not None:
        return Path(artifact_root)
    if engine is not None and engine.url.database is not None:
        return Path(engine.url.database).parent / "artifacts"
    return Path("artifacts")


def _find_proposal(workspace: dict, proposal_id: str | None) -> dict | None:
    if proposal_id is None:
        return None
    proposals = workspace.get("artifactDeliveryProposals")
    if not isinstance(proposals, dict):
        return None
    proposal = proposals.get(proposal_id)
    return proposal if isinstance(proposal, dict) else None


def _missing_proposal(proposal_id: str | None) -> dict:
    return {
        "ok": False,
        "reason": "delivery_proposal_not_found",
        "proposalId": proposal_id,
    }


def _terminal_confirmation_error(proposal: dict) -> str | None:
    status = proposal.get("status")
    if status == "declined":
        return "delivery_declined"
    if status == "stale":
        return "artifact_snapshot_changed"
    if status == "uploaded":
        return "delivery_already_uploaded"
    return None


def _upload_readiness_error(
    proposal: dict,
    *,
    ready_statuses: frozenset[str] = _UPLOAD_READY_STATUSES,
) -> dict | None:
    status = proposal.get("status")
    if status == "declined":
        return {"ok": False, "reason": "delivery_declined"}
    if status == "stale":
        return {"ok": False, "reason": "artifact_snapshot_changed"}
    if status not in ready_statuses:
        return {"ok": False, "reason": "delivery_not_confirmed"}
    return None


def _public_proposal(proposal: dict) -> dict:
    public = {
        key: proposal.get(key)
        for key in (
            "id",
            "artifactId",
            "artifactKind",
            "packageFormatVersion",
            "packageKind",
            "domainType",
            "stageProducedBy",
            "stageHandoffTo",
            "primaryMemberId",
            "groupId",
            "filename",
            "sha256",
            "sizeBytes",
            "manifestSummary",
            "status",
            "confirmationEventIds",
            "confirmedByUserId",
            "uploadResult",
        )
    }
    public["confirmationEventIds"] = list(proposal.get("confirmationEventIds") or [])
    if proposal.get("deliveredVariant") is not None:
        public["deliveredVariant"] = proposal.get("deliveredVariant")
    if proposal.get("deliveredArtifactId") is not None:
        public["deliveredArtifactId"] = proposal.get("deliveredArtifactId")
    return public


def _artifact_manifest_summary(artifact) -> dict | None:
    if artifact.kind != "artifact-package":
        return None
    return _manifest_summary(artifact.manifest)


def _manifest_summary(manifest: dict | None) -> dict | None:
    if not isinstance(manifest, dict):
        return None
    if manifest.get("artifactFormatVersion") == "1.0":
        summary = {
            key: manifest[key]
            for key in (
                "artifactFormatVersion",
                "packageKind",
                "domainType",
                "schemaVersion",
                "id",
                "title",
                "primaryMemberId",
            )
            if key in manifest
        }
        stage = manifest.get("stage")
        if isinstance(stage, dict):
            produced_by = _clean_string(stage.get("producedBy"))
            handoff_to = _clean_string(stage.get("handoffTo"))
            if produced_by is not None:
                summary["stageProducedBy"] = produced_by
            if handoff_to is not None:
                summary["stageHandoffTo"] = handoff_to
        return summary or None
    summary = {
        key: manifest[key]
        for key in ("bundleType", "scenarioId", "sessionId", "producedBy", "handoffTo")
        if key in manifest
    }
    primary = manifest.get("primary")
    if isinstance(primary, dict):
        primary_role = _clean_string(primary.get("role"))
        if primary_role is not None:
            summary["primaryRole"] = primary_role
    return summary or None


def _artifact_snapshot_changed(proposal: dict, artifact) -> bool:
    return any(
        (
            proposal.get("artifactKind") != artifact.kind,
            proposal.get("packageFormatVersion") != artifact.package_format_version,
            proposal.get("packageKind") != artifact.package_kind,
            proposal.get("domainType") != artifact.domain_type,
            proposal.get("stageProducedBy") != artifact.stage_produced_by,
            proposal.get("stageHandoffTo") != artifact.stage_handoff_to,
            proposal.get("primaryMemberId") != artifact.primary_member_id,
            proposal.get("path") != artifact.path,
            proposal.get("sha256") != artifact.sha256,
            proposal.get("sizeBytes") != artifact.size_bytes,
        ),
    )


def _public_upload_result(response: dict, local_path: str, action_name: str) -> dict:
    result = {
        "ok": bool(response.get("ok")),
        "action": response.get("action") or action_name,
    }
    data = _sanitize_local_path(response.get("data"), local_path)
    if data is not None:
        result["data"] = data
    reason = response.get("reason")
    if isinstance(reason, str) and reason.strip():
        result["reason"] = _sanitize_local_path(reason.strip(), local_path)
    error = response.get("error")
    if isinstance(error, str) and error.strip():
        result["error"] = _sanitize_local_path(error.strip(), local_path)
    return result


def _increment_attempts(proposal: dict) -> None:
    attempts = proposal.get("attempts")
    proposal["attempts"] = attempts + 1 if isinstance(attempts, int) else 1


def _private_upload_user_authorized(proposal: dict, user_id: str | None) -> bool:
    if user_id is None:
        return False
    allowed = {
        _clean_user_id(proposal.get("confirmedByUserId")),
        _clean_user_id(proposal.get("proposedByUserId")),
    }
    allowed.discard(None)
    return user_id in allowed


def _response_indicates_unsupported_private_upload(response: dict) -> bool:
    indicators = ("unsupported", "unknown action", "no handler", "not implemented")
    haystack = " ".join(_response_strings(response)).casefold()
    return any(indicator in haystack for indicator in indicators)


def _response_strings(value) -> list[str]:
    if isinstance(value, dict):
        strings: list[str] = []
        for item in value.values():
            strings.extend(_response_strings(item))
        return strings
    if isinstance(value, list):
        strings = []
        for item in value:
            strings.extend(_response_strings(item))
        return strings
    if isinstance(value, str):
        return [value]
    return []


def _sanitize_local_path(value, local_path: str):
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            cleaned = _sanitize_local_path(item, local_path)
            if cleaned is not None:
                sanitized[key] = cleaned
        return sanitized
    if isinstance(value, list):
        return [
            cleaned
            for item in value
            if (cleaned := _sanitize_local_path(item, local_path)) is not None
        ]
    if isinstance(value, str) and local_path in value:
        return value.replace(local_path, "[redacted-local-path]")
    return value


def _runtime_event_id(workspace: dict) -> str | None:
    runtime = workspace.get("_runtimeContext")
    if not isinstance(runtime, dict):
        return None
    return _clean_string(runtime.get("eventId")) or _clean_string(runtime.get("messageId"))


def _runtime_user_id(workspace: dict) -> str | None:
    runtime = workspace.get("_runtimeContext")
    if not isinstance(runtime, dict):
        return None
    return _clean_string(runtime.get("userId"))


def _clean_user_id(value) -> str | None:
    if isinstance(value, int):
        return str(value)
    return _clean_string(value)


def _clean_string(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
