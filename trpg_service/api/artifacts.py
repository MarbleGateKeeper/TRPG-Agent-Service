from fastapi import APIRouter

router = APIRouter(prefix="/artifacts", tags=["artifacts"])


@router.get("/{artifact_id}")
def get_artifact(artifact_id: str) -> dict[str, str]:
    return {"artifactId": artifact_id}
