from pathlib import Path

from trpg_service.engine_bridge.subprocesses import CommandResult, run_python_script

_VENDORED_SERVICE_ROOT = Path(__file__).resolve().parents[1]


class ValidationBridge:
    def __init__(
        self,
        skill_source_root: str | Path | None = None,
        timeout_sec: float = 30.0,
    ):
        self.skill_source_root = Path(
            skill_source_root if skill_source_root is not None else _VENDORED_SERVICE_ROOT
        )
        self.timeout_sec = timeout_sec

    def validate(self, artifact_path: str | Path, schema: str | None = None) -> CommandResult:
        args = [str(Path(artifact_path))]
        if schema:
            args.extend(["--schema", schema])
        return run_python_script(
            self.skill_source_root / "engine" / "validate.py",
            args,
            timeout_sec=self.timeout_sec,
        )
