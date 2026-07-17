import subprocess
import time
from pathlib import Path

from trpg_service.engine_bridge import validate as validate_bridge
from trpg_service.engine_bridge.validate import ValidationBridge


def _deny_subprocess(*_args, **_kwargs):
    raise AssertionError("validation bridge must not launch a subprocess")


def test_validation_bridge_invokes_vendored_validator_in_process(
    tmp_path,
    monkeypatch,
):
    target = tmp_path / "demo.run.json"
    target.write_text("{}", encoding="utf-8")
    calls = []

    def fake_validate_file(path: Path, schema: str | None = None) -> list[str]:
        calls.append((path, schema))
        return []

    monkeypatch.setattr(validate_bridge.engine_validate, "validate_file", fake_validate_file)
    monkeypatch.setattr(
        validate_bridge.engine_validate,
        "_schema_name_for",
        lambda _path, schema: schema,
    )
    monkeypatch.setattr(subprocess, "run", _deny_subprocess)

    result = ValidationBridge().validate(target, schema="run-state")

    assert result.ok is True
    assert result.returncode == 0
    assert result.stdout == f"✓ {target}\n"
    assert result.stderr == ""
    assert calls == [(target, "run-state")]
    assert result.command[-3:] == (str(target), "--schema", "run-state")


def test_validation_bridge_preserves_cli_lint_output(tmp_path, monkeypatch):
    target = tmp_path / "demo.scenario.json"
    target.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        validate_bridge.engine_validate,
        "validate_file",
        lambda _path, _schema=None: [],
    )
    monkeypatch.setattr(
        validate_bridge.engine_validate,
        "_schema_name_for",
        lambda _path, _schema: "scenario",
    )
    monkeypatch.setattr(
        validate_bridge.engine_validate,
        "lint_scenario",
        lambda _payload: (["[root] invalid"], ["review this"]),
    )

    result = ValidationBridge().validate(target)

    assert result.ok is False
    assert result.returncode == 1
    assert result.stdout == (
        f"✗ {target} —— 不合 1 处：\n"
        "    [root] invalid\n"
        "    ⚠ review this\n"
    )
    assert result.stderr == ""


def test_validation_bridge_returns_timeout_result(tmp_path, monkeypatch):
    target = tmp_path / "slow.json"
    target.write_text("{}", encoding="utf-8")

    def slow_validate(_path: Path, _schema: str | None = None) -> list[str]:
        time.sleep(0.2)
        return []

    monkeypatch.setattr(validate_bridge.engine_validate, "validate_file", slow_validate)
    monkeypatch.setattr(
        validate_bridge.engine_validate,
        "_schema_name_for",
        lambda _path, schema: schema,
    )

    result = ValidationBridge(timeout_sec=0.01).validate(target)

    assert result.ok is False
    assert result.returncode == -1
    assert result.stdout == ""
    assert result.stderr == "python script timed out after 0.01 seconds"


def test_validation_bridge_fails_closed_on_exception(tmp_path, monkeypatch):
    target = tmp_path / "broken.json"
    target.write_text("{}", encoding="utf-8")

    def broken_validate(_path: Path, _schema: str | None = None) -> list[str]:
        raise RuntimeError("validator exploded")

    monkeypatch.setattr(validate_bridge.engine_validate, "validate_file", broken_validate)

    result = ValidationBridge().validate(target)

    assert result.ok is False
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "in-process validation failed: RuntimeError('validator exploded')"
