from __future__ import annotations

import json
import queue
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from trpg_service.engine import validate as engine_validate

_VENDORED_VALIDATE_SCRIPT = Path(engine_validate.__file__).resolve()


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    command: tuple[str, ...]


class ValidationBridge:
    def __init__(self, timeout_sec: float = 30.0):
        self.timeout_sec = timeout_sec

    def validate(self, artifact_path: str | Path, schema: str | None = None) -> CommandResult:
        artifact_path = Path(artifact_path)
        command = [sys.executable, str(_VENDORED_VALIDATE_SCRIPT), str(artifact_path)]
        if schema:
            command.extend(["--schema", schema])

        results: queue.Queue[tuple[int, str, str]] = queue.Queue(maxsize=1)
        worker = threading.Thread(
            target=_run_validation,
            args=(results, artifact_path, schema),
            daemon=True,
            name="trpg-validation-bridge",
        )
        worker.start()
        try:
            returncode, stdout, stderr = results.get(timeout=max(0.0, self.timeout_sec))
        except queue.Empty:
            timeout_text = f"{self.timeout_sec:g}"
            return CommandResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=f"python script timed out after {timeout_text} seconds",
                command=tuple(command),
            )
        return CommandResult(
            ok=returncode == 0,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            command=tuple(command),
        )


def _run_validation(
    results: queue.Queue[tuple[int, str, str]],
    artifact_path: Path,
    schema: str | None,
) -> None:
    try:
        stdout, returncode = _validation_output(artifact_path, schema)
        results.put((returncode, stdout, ""))
    except BaseException as exc:
        results.put((1, "", f"in-process validation failed: {exc!r}"))


def _validation_output(artifact_path: Path, schema: str | None) -> tuple[str, int]:
    if not artifact_path.exists():
        return f"✗ {artifact_path}：文件不存在\n", 1

    schema_name = engine_validate._schema_name_for(artifact_path, schema)
    errors = engine_validate.validate_file(artifact_path, schema)
    warnings: list[str] = []
    has_json_error = any("不是合法 JSON" in error for error in errors)
    if schema_name in ("scenario", "segment-shard") and not has_json_error:
        try:
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            lint_errors, warnings = engine_validate.lint_scenario(payload)
            errors = [*errors, *lint_errors]
        except Exception:
            pass
    if schema_name == "session" and not has_json_error:
        try:
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            lint_errors, warnings = engine_validate.lint_session(payload, artifact_path)
            errors = [*errors, *lint_errors]
        except Exception:
            pass
    if schema_name == "run-state" and not has_json_error:
        try:
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            lint_errors, warnings = engine_validate.lint_runstate(payload)
            errors = [*errors, *lint_errors]
        except Exception:
            pass

    lines: list[str] = []
    if errors:
        lines.append(f"✗ {artifact_path} —— 不合 {len(errors)} 处：")
        lines.extend(f"    {error}" for error in errors)
    else:
        lines.append(f"✓ {artifact_path}")
    lines.extend(f"    ⚠ {warning}" for warning in warnings)
    return "\n".join(lines) + "\n", 1 if errors else 0
