from dataclasses import dataclass

from trpg_service.stage_sessions.build_scenario_readiness import (
    validate_scenario_readiness,
)
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools


@dataclass
class StageBuildTools:
    validation_bridge: object | None = None

    def tool_handlers(self) -> dict:
        return {
            "save_background_package_draft": self.save_background_package_draft,
            "save_rule_package_draft": self.save_rule_package_draft,
            "save_scenario_draft": self.save_scenario_draft,
            "validate_background_package_draft": self.validate_background_package_draft,
            "validate_rule_package_draft": self.validate_rule_package_draft,
            "validate_scenario_draft": self.validate_scenario_draft,
        }

    def save_scenario_draft(self, request: dict, workspace: dict) -> dict:
        scenario = request.get("scenario")
        if not isinstance(scenario, dict):
            return {"ok": False, "reason": "missing_scenario"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="scenario",
            content=scenario,
        )

    def save_background_package_draft(self, request: dict, workspace: dict) -> dict:
        package = request.get("backgroundPackage")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "missing_background_package"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="background-package",
            content=package,
        )

    def save_rule_package_draft(self, request: dict, workspace: dict) -> dict:
        package = request.get("rulePackage")
        if not isinstance(package, dict):
            return {"ok": False, "reason": "missing_rule_package"}
        return self._save_build_draft(
            request=request,
            workspace=workspace,
            draft_type="rule-package",
            content=package,
        )

    def _save_build_draft(
        self,
        request: dict,
        workspace: dict,
        draft_type: str,
        content: dict,
    ) -> dict:
        draft_request = {
            "draftId": request.get("draftId"),
            "draftType": draft_type,
            "title": request.get("title"),
            "content": content,
            "sourceEventIds": request.get("sourceEventIds"),
        }
        result = StageWorkspaceTools().save_draft_version(draft_request, workspace)
        if not result.get("ok"):
            return result
        draft = result["draft"]
        build_workspace = workspace.setdefault("buildWorkspace", {})
        draft_artifacts = build_workspace.setdefault("draftArtifacts", {})
        draft_artifacts[draft_type] = {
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
        validation = self._with_scenario_readiness(validation, draft["content"])
        draft["validation"] = validation
        return {
            "ok": bool(validation.get("ok")),
            "draftId": draft["id"],
            "version": draft["version"],
            "validation": validation,
        }

    def validate_background_package_draft(self, request: dict, workspace: dict) -> dict:
        return self._validate_build_draft(
            request=request,
            workspace=workspace,
            draft_type="background-package",
            schema="background-package",
        )

    def validate_rule_package_draft(self, request: dict, workspace: dict) -> dict:
        return self._validate_build_draft(
            request=request,
            workspace=workspace,
            draft_type="rule-package",
            schema="rule-package",
        )

    def _validate_build_draft(
        self,
        request: dict,
        workspace: dict,
        draft_type: str,
        schema: str,
    ) -> dict:
        draft_id = request.get("draftId")
        if not isinstance(draft_id, str) or not draft_id.strip():
            return {"ok": False, "reason": "missing_draft_id"}
        draft = self._find_draft(workspace, draft_id.strip(), draft_type)
        if draft is None:
            return {
                "ok": False,
                "reason": "draft_not_found",
                "draftId": draft_id,
            }
        validation = self._validate_payload(draft["content"], schema=schema)
        draft["validation"] = validation
        return {
            "ok": bool(validation.get("ok")),
            "draftId": draft["id"],
            "version": draft["version"],
            "validation": validation,
        }

    def _find_draft(
        self,
        workspace: dict,
        draft_id: str,
        draft_type: str = "scenario",
    ) -> dict | None:
        for draft in workspace.get("draftVersions") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("id") == draft_id and draft.get("draftType") == draft_type:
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

    def _with_scenario_readiness(self, validation: dict, scenario: dict) -> dict:
        readiness = validate_scenario_readiness(scenario)
        merged = dict(validation)
        errors = list(merged.get("errors") or [])
        errors.extend(readiness["errors"])
        warnings = list(merged.get("warnings") or [])
        warnings.extend(readiness["warnings"])
        merged["errors"] = errors
        merged["warnings"] = warnings
        merged["readiness"] = readiness
        merged["ok"] = bool(merged.get("ok")) and readiness["ok"]
        return merged
