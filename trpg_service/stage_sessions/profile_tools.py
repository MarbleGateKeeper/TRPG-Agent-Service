from dataclasses import dataclass

from trpg_service.materials.paging import non_negative_int, positive_int
from trpg_service.stage_sessions.profiles import StageProfileProvider
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin

_MAX_REFERENCE_CHARS = 16000


@dataclass
class StageProfileTools(ToolDefinitionProviderMixin):
    provider: StageProfileProvider

    def _tool_handlers(self) -> dict:
        return {
            "read_stage_reference": self.read_stage_reference,
        }

    def read_stage_reference(self, request: dict, workspace: dict) -> dict:
        name = request.get("name")
        if not isinstance(name, str) or not name.strip():
            return {"ok": False, "reason": "reference_not_found"}
        runtime_context = workspace.get("_runtimeContext")
        stage = runtime_context.get("stage") if isinstance(runtime_context, dict) else None
        if not isinstance(stage, str) or not stage.strip():
            return {"ok": False, "reason": "reference_not_found"}
        clean_name = name.strip()
        content = self.provider.read_reference(stage.strip(), clean_name)
        if content is None:
            return {"ok": False, "reason": "reference_not_found", "name": clean_name}
        offset = non_negative_int(request.get("offset"), default=0)
        limit = positive_int(
            request.get("limit"),
            default=_MAX_REFERENCE_CHARS,
            maximum=_MAX_REFERENCE_CHARS,
        )
        chunk = content[offset : offset + limit]
        truncated = offset + len(chunk) < len(content)
        next_offset = offset + len(chunk)
        hint = (
            f"Reference truncated; call read_stage_reference with offset={next_offset} "
            f"to continue."
            if truncated
            else None
        )
        result = {
            "ok": True,
            "stage": stage.strip(),
            "name": clean_name,
            "content": chunk,
            "offset": offset,
            "totalChars": len(content),
            "truncated": truncated,
        }
        if hint is not None:
            result["hint"] = hint
        return result
