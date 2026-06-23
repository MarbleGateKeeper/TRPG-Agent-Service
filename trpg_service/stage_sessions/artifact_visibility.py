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
    if group_id is None:
        return True
    if not isinstance(source, dict):
        return True
    source_type = source.get("type")
    if source_type not in {"build-world-stage", "prepare-world-stage"}:
        return True
    artifact_group_id = source.get("groupId")
    if not isinstance(artifact_group_id, str) or not artifact_group_id.strip():
        return True
    return artifact_group_id.strip() == group_id
