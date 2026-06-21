from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_artifact


class DatabaseArtifactPathResolver:
    def __init__(self, engine: Engine):
        self.engine = engine

    def __call__(self, artifact_id: str) -> Path | None:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, artifact_id)
            if artifact is None:
                return None
            return Path(artifact.path)
