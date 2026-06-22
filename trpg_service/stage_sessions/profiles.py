from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class StageProfile:
    stage: str
    path: str
    sha256: str
    content: str


@dataclass
class StageProfileProvider:
    skill_source_root: Path

    def __init__(self, skill_source_root: str | Path):
        self.skill_source_root = Path(skill_source_root).resolve()
        self._cache: dict[str, StageProfile] = {}

    def profile_for(self, stage: str) -> StageProfile | None:
        if stage in self._cache:
            return self._cache[stage]
        path = self.skill_source_root / "skills" / stage / "SKILL.md"
        if not path.exists() or not path.is_file():
            return None
        content = path.read_text(encoding="utf-8")
        profile = StageProfile(
            stage=stage,
            path=path.relative_to(self.skill_source_root).as_posix(),
            sha256=sha256(content.encode("utf-8")).hexdigest(),
            content=content,
        )
        self._cache[stage] = profile
        return profile
