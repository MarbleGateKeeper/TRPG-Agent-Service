from dataclasses import dataclass

from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin

from trpg_service.stage_sessions.workspace_tools import (
    StageWorkspaceTools,
    latest_draft_by_id,
)


@dataclass
class StagePrepareDraftTools(ToolDefinitionProviderMixin):
    validation_bridge: object | None = None

    def _tool_handlers(self) -> dict:
        return {
            "save_session_draft": self.save_session_draft,
            "validate_session_draft": self.validate_session_draft,
        }

    def save_session_draft(self, request: dict, workspace: dict) -> dict:
        session = request.get("session")
        if not isinstance(session, dict):
            return {"ok": False, "reason": "missing_session"}
        draft_request = {
            "draftId": request.get("draftId"),
            "draftType": "session",
            "title": request.get("title"),
            "content": session,
            "sourceEventIds": request.get("sourceEventIds"),
        }
        result = StageWorkspaceTools().save_draft_version(draft_request, workspace)
        if not result.get("ok"):
            return result
        draft = result["draft"]
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        draft_artifacts = prepare_workspace.setdefault("draftArtifacts", {})
        draft_artifacts["session"] = {
            "draftId": draft["id"],
            "version": draft["version"],
            "title": draft.get("title"),
        }
        return result

    def validate_session_draft(self, request: dict, workspace: dict) -> dict:
        draft_id = request.get("draftId")
        if not isinstance(draft_id, str) or not draft_id.strip():
            return {"ok": False, "reason": "missing_draft_id"}
        draft = self._find_draft(workspace, draft_id.strip())
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": draft_id,
            }
        validation = self._validate_payload(draft["content"], schema="session")
        draft["validation"] = validation
        return {
            "ok": bool(validation.get("ok")),
            "draftId": draft["id"],
            "version": draft["version"],
            "validation": validation,
        }

    def _find_draft(self, workspace: dict, draft_id: str) -> dict | None:
        return latest_draft_by_id(
            workspace.get("draftVersions"),
            draft_id,
            draft_type="session",
        )

    def _validate_payload(self, payload: dict, schema: str) -> dict:
        if self.validation_bridge is None:
            return {
                "ok": False,
                "schema": schema,
                "errors": ["validation bridge is not configured"],
            }
        if hasattr(self.validation_bridge, "validate_json_payload"):
            result = self.validation_bridge.validate_json_payload(payload, schema)
            return result if isinstance(result, dict) else {"ok": False, "schema": schema}
        return {
            "ok": False,
            "schema": schema,
            "errors": ["validation bridge does not support JSON payload validation"],
        }
