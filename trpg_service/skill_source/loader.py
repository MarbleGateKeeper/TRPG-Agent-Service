from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


class SkillSourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class SkillSourceSnapshot:
    root_path: Path
    file_hashes: dict[str, str]
    skill_version_label: str | None = None


class SkillSourceLoader:
    REQUIRED_PATHS = (
        "skills/build-world/SKILL.md",
        "skills/prepare-world/SKILL.md",
        "skills/run-world/SKILL.md",
        "schemas",
        "engine/validate.py",
        "engine/bundle.py",
    )

    def __init__(self, root_path: str | Path):
        self.root_path = Path(root_path).resolve()

    def validate_layout(self) -> None:
        for rel in self.REQUIRED_PATHS:
            path = self.root_path / rel
            if not path.exists():
                raise SkillSourceError(f"missing required path: {path}")

    def create_snapshot(self) -> SkillSourceSnapshot:
        self.validate_layout()
        hashes: dict[str, str] = {}
        for path in sorted(self.root_path.rglob("*")):
            if path.is_file() and ".git" not in path.parts:
                rel = path.relative_to(self.root_path).as_posix()
                hashes[rel] = sha256(path.read_bytes()).hexdigest()
        return SkillSourceSnapshot(root_path=self.root_path, file_hashes=hashes)

    def assert_not_under_source(self, target: str | Path) -> None:
        target_path = Path(target).resolve()
        try:
            target_path.relative_to(self.root_path)
        except ValueError:
            return
        raise SkillSourceError(f"refusing to write under source Skill root: {target_path}")

    def engine_script(self, name: str) -> Path:
        if name not in {"validate.py", "bundle.py"}:
            raise SkillSourceError(f"unsupported engine script: {name}")
        path = self.root_path / "engine" / name
        if not path.exists():
            raise SkillSourceError(f"missing engine script: {path}")
        return path
