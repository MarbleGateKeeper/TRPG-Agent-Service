from sqlalchemy.orm import Session

from trpg_service.storage.models import ArtifactRecord


def add_artifact(session: Session, artifact: ArtifactRecord) -> ArtifactRecord:
    session.add(artifact)
    session.flush()
    session.refresh(artifact)
    return artifact


def get_artifact(session: Session, artifact_id: str) -> ArtifactRecord | None:
    return session.get(ArtifactRecord, artifact_id)
