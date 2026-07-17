from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

_VENDORED_PROFILE_ROOT = Path(__file__).resolve().parent / "profile_resources"

STAGE_PROFILE_REFERENCE_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "build-world": (
        "onboarding.md",
        "intake-and-scale.md",
        "revise-and-interject.md",
        "grill-the-author.md",
        "canon-fidelity.md",
        "bundle-and-handoff.md",
        "player-facing-packaging.md",
        "creation-texture.md",
        "bgpkg.md",
        "rule-system.md",
        "rule-package-build.md",
        "worldgen-protocol.md",
        "content-system.md",
        "experience-engine.md",
        "setting-fill.md",
        "theme-filter.md",
        "seed-potential.md",
        "selfrunkit-beats-nodes.md",
        "peak-end.md",
        "surprise.md",
        "simulation-pillar.md",
        "sea-generation.md",
        "contact-arc.md",
        "diversity-engine.md",
        "dramatic-irony.md",
        "mega-campaign.md",
        "side-threads.md",
        "forward-sim.md",
        "author-review-export.md",
    ),
    "run-world": (
        "session-state.md",
        "world-tick-and-sim.md",
        "resolution.md",
        "turn-and-narrate.md",
        "multiplayer.md",
        "canon-injection.md",
    ),
}


@dataclass(frozen=True)
class StageProfile:
    stage: str
    path: str
    sha256: str
    content: str


@dataclass
class StageProfileProvider:
    skill_source_root: Path

    def __init__(self, skill_source_root: str | Path | None = None):
        self.skill_source_root = Path(
            skill_source_root if skill_source_root is not None else _VENDORED_PROFILE_ROOT
        ).resolve()
        self._cache: dict[str, StageProfile] = {}
        self._reference_index_cache: dict[str, list[dict]] = {}
        self._reference_content_cache: dict[tuple[str, str], str] = {}

    def profile_for(self, stage: str) -> StageProfile | None:
        if stage not in STAGE_PROFILE_REFERENCE_ALLOWLIST:
            return None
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

    def reference_index(self, stage: str) -> list[dict]:
        cached = self._reference_index_cache.get(stage)
        if cached is not None:
            return [dict(entry) for entry in cached]
        index: list[dict] = []
        for name in STAGE_PROFILE_REFERENCE_ALLOWLIST.get(stage, ()):
            path = self._reference_path(stage, name)
            if path is None or not path.exists() or not path.is_file():
                continue
            content = path.read_text(encoding="utf-8")
            index.append(
                {
                    "name": name,
                    "firstHeading": _first_heading(content),
                    "sizeBytes": len(content.encode("utf-8")),
                }
            )
        self._reference_index_cache[stage] = [dict(entry) for entry in index]
        return index

    def read_reference(self, stage: str, name: str) -> str | None:
        if name not in STAGE_PROFILE_REFERENCE_ALLOWLIST.get(stage, ()):
            return None
        cache_key = (stage, name)
        if cache_key in self._reference_content_cache:
            return self._reference_content_cache[cache_key]
        path = self._reference_path(stage, name)
        if path is None or not path.exists() or not path.is_file():
            return None
        content = path.read_text(encoding="utf-8")
        self._reference_content_cache[cache_key] = content
        return content

    def _references_root(self, stage: str) -> Path:
        return (self.skill_source_root / "skills" / stage / "references").resolve()

    def _reference_path(self, stage: str, name: str) -> Path | None:
        references_root = self._references_root(stage)
        resolved_path = (references_root / name).resolve()
        if not resolved_path.is_relative_to(references_root):
            return None
        return resolved_path


def _first_heading(content: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return ""
