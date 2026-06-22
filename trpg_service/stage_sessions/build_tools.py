from dataclasses import dataclass

from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools


@dataclass
class StageBuildTools:
    validation_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {
            "save_scenario_draft": self.save_scenario_draft,
            "validate_scenario_draft": self.validate_scenario_draft,
        }

    def save_scenario_draft(self, request: dict, workspace: dict) -> dict:
        scenario = request.get("scenario")
        if not isinstance(scenario, dict):
            return {"ok": False, "reason": "missing_scenario"}
        draft_request = {
            "draftId": request.get("draftId"),
            "draftType": "scenario",
            "title": request.get("title"),
            "content": scenario,
            "sourceEventIds": request.get("sourceEventIds"),
        }
        result = StageWorkspaceTools().save_draft_version(draft_request, workspace)
        if not result.get("ok"):
            return result
        draft = result["draft"]
        build_workspace = workspace.setdefault("buildWorkspace", {})
        draft_artifacts = build_workspace.setdefault("draftArtifacts", {})
        draft_artifacts["scenario"] = {
            "draftId": draft["id"],
            "version": draft["version"],
            "title": draft.get("title"),
        }
        return result

    def validate_scenario_draft(self, request: dict, workspace: dict) -> dict:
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
        validation = self._validate_payload(draft["content"], schema="scenario")
        draft["validation"] = validation
        return {
            "ok": bool(validation.get("ok")),
            "draftId": draft["id"],
            "version": draft["version"],
            "validation": validation,
        }

    def _find_draft(self, workspace: dict, draft_id: str) -> dict | None:
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == "scenario":
                return draft
        return None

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
