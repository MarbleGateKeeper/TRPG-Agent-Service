from sqlalchemy.orm import Session

from trpg_service.storage.models import ArtifactDeliveryRecord, ArtifactRecord


def add_artifact(session: Session, artifact: ArtifactRecord) -> ArtifactRecord:
    session.add(artifact)
    session.flush()
    session.refresh(artifact)
    return artifact


def get_artifact(session: Session, artifact_id: str) -> ArtifactRecord | None:
    return session.get(ArtifactRecord, artifact_id)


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
