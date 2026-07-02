from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact


@dataclass(frozen=True)
class ResolvedArtifactPath:
    id: str
    kind: str
    path: Path
    domain_type: str | None = None
    source: dict | None = None


class DatabaseArtifactPathResolver:
    def __init__(self, engine: Engine):
        self.engine = engine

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
                path=Path(artifact.path),
                domain_type=artifact.domain_type,
                source=artifact.source,
            )
