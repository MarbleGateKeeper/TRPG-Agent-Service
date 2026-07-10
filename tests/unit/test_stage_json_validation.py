import json

from trpg_service.engine_bridge.subprocesses import CommandResult
from trpg_service.stage_sessions.validation import StageJsonValidationBridge


class FileBridge:
    def __init__(
        self,
        ok: bool = True,
        *,
        stdout: str | None = None,
        stderr: str | None = None,
        returncode: int | None = None,
    ):
        self.ok = ok
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.calls = []

    def validate(self, artifact_path, schema=None):
        self.calls.append({"artifactPath": artifact_path, "schema": schema})
        payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        return CommandResult(
            ok=self.ok,
            returncode=(
                self.returncode
                if self.returncode is not None
                else (0 if self.ok else 1)
            ),
            stdout=(
                self.stdout
                if self.stdout is not None
                else json.dumps({"seenId": payload["meta"]["id"]})
            ),
            stderr=(
                self.stderr
                if self.stderr is not None
                else ("" if self.ok else "invalid")
            ),
            command=["validate.py", str(artifact_path)],
        )


def test_stage_json_validation_bridge_writes_payload_and_returns_report(tmp_path):
    bridge = FileBridge(ok=True)
    validation = StageJsonValidationBridge(bridge, tmp_path)

    result = validation.validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        schema="scenario",
    )

    assert result["schema"] == "scenario"
    assert result["execution"] == "completed"
    assert result["passed"] is True
    assert result["errorCount"] == 0
    assert result["warningCount"] == 0
    assert result["diagnostics"] == []
    assert result["diagnosticsIncomplete"] is False
    assert len(result["diagnosticDigest"]) == 64
    assert result["audit"] == {
        "returncode": 0,
        "stdout": '{"seenId": "dragon-senate"}',
        "stderr": "",
        "command": ["validate.py", str(bridge.calls[0]["artifactPath"])],
    }
    assert bridge.calls[0]["schema"] == "scenario"
    assert bridge.calls[0]["artifactPath"].exists()


def test_stage_json_validation_bridge_returns_structured_diagnostics(tmp_path):
    bridge = FileBridge(
        ok=False,
        returncode=1,
        stdout=json.dumps(
            {
                "errors": [
                    {
                        "path": ["accessPoints", 0],
                        "message": "'where' is required",
                    },
                    "At least one ending is required",
                ],
                "warnings": ["No optional clue path"],
            }
        ),
        stderr="",
    )
    validation = StageJsonValidationBridge(bridge, tmp_path)

    result = validation.validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        schema="scenario",
    )

    assert result["execution"] == "completed"
    assert result["passed"] is False
    assert result["errorCount"] == 2
    assert result["warningCount"] == 1
    assert result["diagnostics"][0] == {
        "severity": "error",
        "path": "accessPoints/0",
        "message": "'where' is required",
    }
    assert result["diagnosticsIncomplete"] is False
    assert len(result["diagnosticDigest"]) == 64


def test_stage_json_validation_bridge_marks_partial_report_incomplete(tmp_path):
    bridge = FileBridge(
        ok=False,
        returncode=1,
        stdout=json.dumps(
            {
                "errors": [
                    "Recognized domain failure",
                    {"path": ["beats", 1]},
                ]
            }
        ),
    )

    result = StageJsonValidationBridge(bridge, tmp_path).validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        "scenario",
    )

    assert result["execution"] == "completed"
    assert result["errorCount"] == 1
    assert result["diagnosticsIncomplete"] is True


def test_stage_json_validation_bridge_parses_real_validator_text_report(tmp_path):
    bridge = FileBridge(
        ok=False,
        returncode=1,
        stdout=(
            "✗ C:/tmp/stage-draft.json —— 不合 2 处：\n"
            "    [(根)] Additional properties are not allowed "
            "('extraTopLevel' was unexpected)\n"
            "    [party/0/name] Name must not be blank\n"
        ),
        stderr="",
    )

    result = StageJsonValidationBridge(bridge, tmp_path).validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        "campaign",
    )

    assert result["execution"] == "completed"
    assert result["passed"] is False
    assert result["errorCount"] == 2
    assert result["diagnostics"] == [
        {
            "severity": "error",
            "path": "party/0/name",
            "message": "Name must not be blank",
        },
        {
            "severity": "error",
            "path": None,
            "message": (
                "Additional properties are not allowed "
                "('extraTopLevel' was unexpected)"
            ),
        },
    ]
    assert result["diagnosticsIncomplete"] is False


def test_stage_json_validation_bridge_marks_unparseable_failure_as_execution_failed(
    tmp_path,
):
    bridge = FileBridge(
        ok=False,
        returncode=2,
        stdout="not a validation report",
        stderr="traceback",
    )

    result = StageJsonValidationBridge(bridge, tmp_path).validate_json_payload(
        {"meta": {"id": "dragon-senate"}},
        "scenario",
    )

    assert result["execution"] == "failed"
    assert result["passed"] is False
    assert result["diagnosticsIncomplete"] is True
