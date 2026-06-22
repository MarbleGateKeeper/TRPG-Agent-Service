from trpg_service.stage_sessions.prepare_draft_tools import StagePrepareDraftTools


class RecordingValidationBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate_json_payload(self, payload: dict, schema: str):
        self.calls.append({"payload": payload, "schema": schema})
        return {
            "ok": self.ok,
            "schema": schema,
            "errors": [] if self.ok else ["invalid session"],
        }


def test_save_session_draft_records_prepare_workspace_and_draft_version():
    tools = StagePrepareDraftTools()
    workspace = {}
    session = {
        "meta": {"id": "dragon-table", "title": "Dragon Table"},
        "characters": [],
    }

    result = tools.save_session_draft(
        {
            "draftId": "draft_session_1",
            "title": "Dragon Table draft",
            "session": session,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "session"
    assert result["draft"]["version"] == 1
    assert workspace["prepareWorkspace"]["draftArtifacts"]["session"] == {
        "draftId": "draft_session_1",
        "version": 1,
        "title": "Dragon Table draft",
    }
    assert workspace["draftVersions"][0]["content"] == session


def test_validate_session_draft_uses_validator_and_records_result():
    validator = RecordingValidationBridge(ok=True)
    tools = StagePrepareDraftTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": {"meta": {"id": "dragon-table"}},
            }
        ]
    }

    result = tools.validate_session_draft(
        {"draftId": "draft_session_1"},
        workspace,
    )

    assert result == {
        "ok": True,
        "draftId": "draft_session_1",
        "version": 1,
        "validation": {"ok": True, "schema": "session", "errors": []},
    }
    assert validator.calls == [
        {
            "payload": {"meta": {"id": "dragon-table"}},
            "schema": "session",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == {
        "ok": True,
        "schema": "session",
        "errors": [],
    }


def test_validate_session_draft_rejects_missing_draft_without_mutating_workspace():
    tools = StagePrepareDraftTools()
    workspace = {"draftVersions": []}

    result = tools.validate_session_draft({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert workspace == {"draftVersions": []}
