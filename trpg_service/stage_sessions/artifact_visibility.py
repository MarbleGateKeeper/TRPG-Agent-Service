def runtime_group_id(workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return None
    group_id = runtime_context.get("groupId")
    if not isinstance(group_id, str):
        return None
    group_id = group_id.strip()
    return group_id or None


def runtime_stage_session_id(workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return None
    stage_session_id = runtime_context.get("stageSessionId")
    if not isinstance(stage_session_id, str):
        return None
    stage_session_id = stage_session_id.strip()
    return stage_session_id or None


def artifact_visible_to_workspace(source: dict | None, workspace: dict) -> bool:
    artifact = source if not isinstance(source, dict) else None
    artifact_source = _artifact_source(source)
    if _source_type(artifact_source) == "build-workbench-upload":
        return _artifact_visible_to_workbench_upload_workspace(
            artifact,
            artifact_source,
            workspace,
        )
    return artifact_visible_to_group(source, runtime_group_id(workspace))


def artifact_visible_to_group(source: dict | None, group_id: str | None) -> bool:
    artifact = source if not isinstance(source, dict) else None
    artifact_source = _artifact_source(source)
    if _is_v1_artifact_package_record(artifact):
        return _v1_artifact_package_visible_to_group(
            artifact,
            artifact_source,
            group_id,
        )
    if group_id is None:
        return True
    if artifact_source is None:
        return True
    source_type = _source_type(artifact_source)
    if source_type not in {
        "build-world-stage",
        "prepare-world-stage",
        "run-world-stage",
        "prepared-session-run-state",
        "run-turn-live-save",
        "build-workbench-upload",
        "qq-group-import",
    }:
        return True
    artifact_group_id = _artifact_group_id(artifact, artifact_source)
    if not isinstance(artifact_group_id, str) or not artifact_group_id.strip():
        return source_type not in {
            "build-workbench-upload",
            "qq-group-import",
            "prepared-session-run-state",
            "run-turn-live-save",
        }
    return artifact_group_id.strip() == group_id


def _artifact_source(source_or_artifact) -> dict | None:
    if isinstance(source_or_artifact, dict):
        return source_or_artifact
    source = getattr(source_or_artifact, "source", None)
    return source if isinstance(source, dict) else None


def _artifact_group_id(artifact, source: dict) -> str | None:
    if artifact is not None:
        group_id = getattr(artifact, "group_id", None)
        if isinstance(group_id, str) and group_id.strip():
            return group_id.strip()
    source_group_id = source.get("groupId")
    if isinstance(source_group_id, str) and source_group_id.strip():
        return source_group_id.strip()
    return None


def _artifact_stage_session_id(artifact, source: dict) -> str | None:
    if artifact is not None:
        stage_session_id = getattr(artifact, "stage_session_id", None)
        if isinstance(stage_session_id, str) and stage_session_id.strip():
            return stage_session_id.strip()
    source_stage_session_id = source.get("stageSessionId")
    if isinstance(source_stage_session_id, str) and source_stage_session_id.strip():
        return source_stage_session_id.strip()
    return None


def _source_type(source: dict | None) -> str | None:
    if not isinstance(source, dict):
        return None
    value = source.get("type")
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _artifact_visible_to_workbench_upload_workspace(
    artifact,
    source: dict | None,
    workspace: dict,
) -> bool:
    if not isinstance(source, dict):
        return False
    group_id = runtime_group_id(workspace)
    artifact_group_id = _artifact_group_id(artifact, source)
    if (
        isinstance(group_id, str)
        and isinstance(artifact_group_id, str)
        and artifact_group_id.strip()
    ):
        return artifact_group_id.strip() == group_id
    stage_session_id = runtime_stage_session_id(workspace)
    artifact_stage_session_id = _artifact_stage_session_id(artifact, source)
    if not isinstance(stage_session_id, str) or not isinstance(
        artifact_stage_session_id,
        str,
    ):
        return False
    return artifact_stage_session_id == stage_session_id


def _is_v1_artifact_package_record(artifact) -> bool:
    return artifact is not None and getattr(artifact, "kind", None) == "artifact-package"


def _v1_artifact_package_visible_to_group(
    artifact,
    source: dict | None,
    group_id: str | None,
) -> bool:
    if not isinstance(source, dict) or not source:
        return False
    source_type = _source_type(source)
    if source_type in {
        "build-world-stage",
        "prepare-world-stage",
        "run-world-stage",
        "prepared-session-run-state",
        "run-turn-live-save",
        "build-workbench-upload",
        "qq-group-import",
    }:
        artifact_group_id = _artifact_group_id(artifact, source)
        if group_id is None or artifact_group_id is None:
            return False
        return artifact_group_id == group_id
    if source_type in {"imported-local", "uploaded-multipart"}:
        return True
    return False
