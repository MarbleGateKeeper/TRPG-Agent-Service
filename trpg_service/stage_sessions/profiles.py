from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


STAGE_PROFILE_REFERENCE_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "build-world": (
        "worldgen-protocol.md",
        "canon-fidelity.md",
    ),
    "prepare-world": (
        "session-zero.md",
        "arrival-texture.md",
    ),
    "run-world": (
        "session-state.md",
    ),
}


@dataclass(frozen=True)
class StageProfileReference:
    path: str
    sha256: str
    content: str


@dataclass(frozen=True)
class StageProfile:
    stage: str
    path: str
    sha256: str
    content: str
    references: tuple[StageProfileReference, ...]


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
            references=tuple(self._references_for(stage)),
        )
        self._cache[stage] = profile
        return profile

    def _references_for(self, stage: str) -> list[StageProfileReference]:
        stage_root = self.skill_source_root / "skills" / stage
        references_root = (stage_root / "references").resolve()
        references: list[StageProfileReference] = []
        for name in STAGE_PROFILE_REFERENCE_ALLOWLIST.get(stage, ()):
            path = references_root / name
            resolved_path = path.resolve()
            if not resolved_path.is_relative_to(references_root):
                continue
            if not resolved_path.exists() or not resolved_path.is_file():
                continue
            content = resolved_path.read_text(encoding="utf-8")
            references.append(
                StageProfileReference(
                    path=resolved_path.relative_to(self.skill_source_root).as_posix(),
                    sha256=sha256(content.encode("utf-8")).hexdigest(),
                    content=content,
                )
            )
        return references
