import json

from trpg_service.engine_bridge.subprocesses import CommandResult
from trpg_service.stage_sessions.validation import StageJsonValidationBridge


class FileBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate(self, artifact_path, schema=None):
        self.calls.append({"artifactPath": artifact_path, "schema": schema})
        payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        return CommandResult(
            ok=self.ok,
            returncode=0 if self.ok else 1,
            stdout=json.dumps({"seenId": payload["meta"]["id"]}),
            stderr="" if self.ok else "invalid",
            command=["validate.py", str(artifact_path)],
        )


def test_stage_json_validation_bridge_writes_payload_and_returns_report(tmp_path):
    bridge = FileBridge(ok=True)
    validation = StageJsonValidationBridge(bridge, tmp_path)

    result = validation.validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        schema="scenario",
    )

    assert result == {
        "ok": True,
        "schema": "scenario",
        "returncode": 0,
        "stdout": '{"seenId": "dragon-senate"}',
        "stderr": "",
        "command": ["validate.py", str(bridge.calls[0]["artifactPath"])],
    }
    assert bridge.calls[0]["schema"] == "scenario"
    assert bridge.calls[0]["artifactPath"].exists()


def test_stage_json_validation_bridge_reports_invalid_result(tmp_path):
    bridge = FileBridge(ok=False)
    validation = StageJsonValidationBridge(bridge, tmp_path)

    result = validation.validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        schema="scenario",
    )

    assert result["ok"] is False
    assert result["returncode"] == 1
    assert result["stderr"] == "invalid"
