from pathlib import Path

from trpg_service.engine_bridge.subprocesses import CommandResult, run_python_script


class ValidationBridge:
    def __init__(self, skill_source_root: str | Path):
        self.skill_source_root = Path(skill_source_root)

    def validate(self, artifact_path: str | Path, schema: str | None = None) -> CommandResult:
        args = [str(Path(artifact_path))]
        if schema:
            args.extend(["--schema", schema])
        return run_python_script(self.skill_source_root / "engine" / "validate.py", args)
