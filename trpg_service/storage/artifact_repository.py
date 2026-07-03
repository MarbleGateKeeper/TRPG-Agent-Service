from pathlib import Path

from sqlalchemy.orm import Session

from trpg_service.storage.models import (
    ArtifactDeliveryRecord,
    ArtifactRecord,
    StageSessionRecord,
)


def add_artifact(session: Session, artifact: ArtifactRecord) -> ArtifactRecord:
    if artifact.stage_session_id is not None:
        stage_session = session.get(StageSessionRecord, artifact.stage_session_id)
        if stage_session is None:
            artifact.stage_session_id = None
    session.add(artifact)
    session.flush()
    session.refresh(artifact)
    return artifact


def get_artifact(session: Session, artifact_id: str) -> ArtifactRecord | None:
    return session.get(ArtifactRecord, artifact_id)


def artifact_abs_path(artifact: ArtifactRecord, artifact_root: str | Path) -> Path:
    if artifact.path.startswith("memory://"):
        return Path(artifact.path)
    path = Path(artifact.path)
    if path.is_absolute():
        return path
    return Path(artifact_root) / path


def add_artifact_delivery(
    session: Session,
    delivery: ArtifactDeliveryRecord,
) -> ArtifactDeliveryRecord:
    session.add(delivery)
    session.flush()
    session.refresh(delivery)
    return delivery


def get_artifact_delivery(
    session: Session,
    delivery_id: str,
) -> ArtifactDeliveryRecord | None:
    return session.get(ArtifactDeliveryRecord, delivery_id)
