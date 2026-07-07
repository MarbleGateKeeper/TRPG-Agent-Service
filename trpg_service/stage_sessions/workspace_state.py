from copy import deepcopy

DRAFT_CONTENT_RETENTION = 3


def build_workspace(workspace: dict) -> dict:
    return _dict_container(workspace, "buildWorkspace")


def prepare_workspace(workspace: dict) -> dict:
    return _dict_container(workspace, "prepareWorkspace")


def run_workspace(workspace: dict) -> dict:
    return _dict_container(workspace, "runWorkspace")


def build_workbench(workspace: dict) -> dict:
    return _dict_container(workspace, "buildWorkbench")


def draft_versions(workspace: dict) -> list[dict]:
    return _list_container(workspace, "draftVersions")


def material_index(workspace: dict) -> list[dict]:
    return _list_container(workspace, "materialIndex")


def workspace_index(workspace: dict) -> dict:
    return _dict_container(workspace, "workspaceIndex")


def runtime_context(workspace: dict) -> dict:
    value = workspace.get("_runtimeContext")
    return deepcopy(value) if isinstance(value, dict) else {}


def set_runtime_context(workspace: dict, value: dict) -> None:
    workspace["_runtimeContext"] = dict(value)


def append_draft(workspace: dict, draft: dict) -> dict:
    stored = deepcopy(draft)
    versions = draft_versions(workspace)
    versions.append(stored)
    _prune_stale_draft_content(versions, stored.get("draftType"))
    return stored


def _prune_stale_draft_content(versions: list, draft_type) -> None:
    if not isinstance(draft_type, str):
        return
    same_type = sorted(
        (d for d in versions if isinstance(d, dict) and d.get("draftType") == draft_type),
        key=lambda d: d.get("version") if isinstance(d.get("version"), int) else -1,
    )
    for stale in same_type[:-DRAFT_CONTENT_RETENTION]:
        stale.pop("content", None)


def latest_draft(workspace: dict, product_type: str) -> dict | None:
    candidates = [
        draft
        for draft in draft_versions(workspace)
        if isinstance(draft, dict) and draft.get("draftType") == product_type
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda draft: draft.get("version") if isinstance(draft.get("version"), int) else -1,
    )


def upsert_by_id(items: list[dict], entry: dict) -> None:
    entry_id = entry.get("id")
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get("id") == entry_id:
            items[index] = deepcopy(entry)
            return
    items.append(deepcopy(entry))


def _dict_container(workspace: dict, key: str) -> dict:
    value = workspace.get(key)
    if not isinstance(value, dict):
        value = {}
        workspace[key] = value
    return value


def _list_container(workspace: dict, key: str) -> list[dict]:
    value = workspace.get(key)
    if not isinstance(value, list):
        value = []
        workspace[key] = value
    return value
