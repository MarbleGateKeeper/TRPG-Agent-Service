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


def test_save_background_package_draft_records_build_workspace_pointer():
    tools = StageBuildTools()
    workspace = {}
    package = {
        "meta": {"id": "old-city", "title": "Old City"},
        "canon": {"summaries": []},
    }

    result = tools.save_background_package_draft(
        {
            "draftId": "draft_bg_1",
            "title": "Old City draft",
            "backgroundPackage": package,
            "sourceEventIds": ["sev_1"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "background-package"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["background-package"] == {
        "draftId": "draft_bg_1",
        "version": 1,
        "title": "Old City draft",
    }
    assert workspace["draftVersions"][0]["content"] == package


def test_save_rule_package_draft_records_build_workspace_pointer():
    tools = StageBuildTools()
    workspace = {}
    package = {
        "meta": {"id": "risk-die", "title": "Risk Die"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
    }

    result = tools.save_rule_package_draft(
        {
            "draftId": "draft_rule_1",
            "title": "Risk Die draft",
            "rulePackage": package,
            "sourceEventIds": ["sev_2"],
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["draft"]["draftType"] == "rule-package"
    assert result["draft"]["version"] == 1
    assert workspace["buildWorkspace"]["draftArtifacts"]["rule-package"] == {
        "draftId": "draft_rule_1",
        "version": 1,
        "title": "Risk Die draft",
    }
    assert workspace["draftVersions"][0]["content"] == package


def test_validate_library_package_draft_uses_schema_name_and_records_result():
    validator = RecordingValidationBridge(ok=True)
    tools = StageBuildTools(validation_bridge=validator)
    workspace = {
        "draftVersions": [
            {
                "id": "draft_bg_1",
                "draftType": "background-package",
                "version": 1,
                "content": {"meta": {"id": "old-city"}},
            }
        ]
    }

    result = tools.validate_background_package_draft(
        {"draftId": "draft_bg_1"},
        workspace,
    )

    assert result == {
        "ok": True,
        "draftId": "draft_bg_1",
        "version": 1,
        "validation": {"ok": True, "schema": "background-package", "errors": []},
    }
    assert validator.calls == [
        {
            "payload": {"meta": {"id": "old-city"}},
            "schema": "background-package",
        }
    ]
    assert workspace["draftVersions"][0]["validation"] == {
        "ok": True,
        "schema": "background-package",
        "errors": [],
    }


def test_validate_rule_package_draft_rejects_missing_draft():
    tools = StageBuildTools()
    workspace = {"draftVersions": []}

    result = tools.validate_rule_package_draft({"draftId": "missing"}, workspace)

    assert result == {
        "ok": False,
        "reason": "draft_not_found",
        "draftId": "missing",
    }
    assert workspace == {"draftVersions": []}
