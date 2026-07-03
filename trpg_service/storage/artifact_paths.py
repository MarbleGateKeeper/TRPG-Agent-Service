from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.artifact_repository import artifact_abs_path, get_artifact


@dataclass(frozen=True)
class ResolvedArtifactPath:
    id: str
    kind: str
    path: Path
    domain_type: str | None = None
    source: dict | None = None


class DatabaseArtifactPathResolver:
    def __init__(self, engine: Engine, artifact_root: str | Path):
        self.engine = engine
        self.artifact_root = Path(artifact_root)

    def __call__(self, artifact_id: str) -> Path | None:
        resolved = self.resolve(artifact_id)
        if resolved is None:
            return None
        return resolved.path

    def resolve(self, artifact_id: str) -> ResolvedArtifactPath | None:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return None
            return ResolvedArtifactPath(
                id=artifact.id,
                kind=artifact.kind,
                path=artifact_abs_path(artifact, self.artifact_root),
                domain_type=artifact.domain_type,
                source=artifact.source,
            )


def relative_artifact_path(path: str | Path, artifact_root: str | Path) -> str:
    value = str(path)
    if value.startswith("memory://"):
        return value

    raw_path = Path(path)
    if not raw_path.is_absolute():
        return PurePosixPath(*raw_path.parts).as_posix()

    root = Path(artifact_root)
    try:
        relative = raw_path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError as exc:
        raise ValueError(f"artifact path is outside artifact root: {raw_path}") from exc
    return PurePosixPath(*relative.parts).as_posix()
