def runtime_group_id(workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return None
    group_id = runtime_context.get("groupId")
    if not isinstance(group_id, str):
        return None
    group_id = group_id.strip()
    return group_id or None


def artifact_visible_to_workspace(source: dict | None, workspace: dict) -> bool:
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
    source_type = artifact_source.get("type")
    if source_type not in {"build-world-stage", "prepare-world-stage"}:
        return True
    artifact_group_id = _artifact_group_id(artifact, artifact_source)
    if not isinstance(artifact_group_id, str) or not artifact_group_id.strip():
        return True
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


def _is_v1_artifact_package_record(artifact) -> bool:
    return artifact is not None and getattr(artifact, "kind", None) == "artifact-package"


def _v1_artifact_package_visible_to_group(
    artifact,
    source: dict | None,
    group_id: str | None,
) -> bool:
    if not isinstance(source, dict) or not source:
        return False
    source_type = source.get("type")
    if source_type in {"build-world-stage", "prepare-world-stage"}:
        artifact_group_id = _artifact_group_id(artifact, source)
        if group_id is None or artifact_group_id is None:
            return False
        return artifact_group_id == group_id
    if source_type in {"imported-local", "uploaded-multipart"}:
        return True
    return False
