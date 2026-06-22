from trpg_service.stage_sessions.build_tools import StageBuildTools


class RecordingValidationBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate_json_payload(self, payload: dict, schema: str):
        self.calls.append({"payload": payload, "schema": schema})
        return {
            "ok": self.ok,
            "schema": schema,
            "errors": [] if self.ok else ["invalid scenario"],
        }


def test_save_scenario_draft_records_build_workspace_and_draft_version():
    tools = StageBuildTools()
    workspace = {}
    scenario = {
        "meta": {"id": "dragon-senate", "title": "Dragon Senate"},
        "playerSetup": {},
    }

    result = tools.save_scenario_draft(
        {
            "draftId": "draft_scn_1",
            "title": "Dragon Senate draft",
            "scenario": scenario,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "scenario"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["scenario"] == {
        "draftId": "draft_scn_1",
        "version": 1,
        "title": "Dragon Senate draft",
    }
    assert workspace["draftVersions"][0]["content"] == scenario


def test_validate_scenario_draft_uses_validator_and_records_result():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "content": {"meta": {"id": "dragon-senate"}},
            }
        ]
    }

    result = tools.validate_scenario_draft(
        {"draftId": "draft_scn_1"},
        workspace,
    )

    assert result == {
        "ok": True,
        "draftId": "draft_scn_1",
        "version": 1,
        "validation": {"ok": True, "schema": "scenario", "errors": []},
    }
    assert validator.calls == [
        {
            "payload": {"meta": {"id": "dragon-senate"}},
            "schema": "scenario",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == {
        "ok": True,
        "schema": "scenario",
        "errors": [],
    }


def test_validate_scenario_draft_rejects_missing_draft_without_mutating_workspace():
    tools = StageBuildTools()
    workspace = {"draftVersions": []}

    result = tools.validate_scenario_draft({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert workspace == {"draftVersions": []}
