from pathlib import Path

from trpg_service.engine_bridge.subprocesses import CommandResult, run_python_script


class BundleBridge:
    def __init__(self, skill_source_root: str | Path):
        self.skill_source_root = Path(skill_source_root)

    def verify(self, bundle_path: str | Path) -> CommandResult:
        return run_python_script(
            self.skill_source_root / "engine" / "bundle.py",
            ["verify", str(Path(bundle_path))],
        )

    def unpack(self, bundle_path: str | Path, output_dir: str | Path) -> CommandResult:
        return run_python_script(
            self.skill_source_root / "engine" / "bundle.py",
            ["unpack", str(Path(bundle_path)), str(Path(output_dir))],
        )
