from types import SimpleNamespace

from trpg_service.stage_sessions.artifact_visibility import artifact_visible_to_workspace


def build_workspace(group_id: str) -> dict:
    return {
        "_runtimeContext": {
            "scope": "group",
            "stage": "build-world",
            "groupId": group_id,
        }
    }


def test_run_world_stage_artifact_visible_only_to_same_group():
    artifact = SimpleNamespace(
        kind="artifact-package",
        group_id="100",
        source={"type": "run-world-stage", "groupId": "100"},
    )

    assert artifact_visible_to_workspace(artifact, build_workspace("100")) is True
    assert artifact_visible_to_workspace(artifact, build_workspace("999")) is False
