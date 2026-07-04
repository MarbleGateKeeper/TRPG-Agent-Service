from trpg_service.runners.run_state_validation import parse_patch_path as _parse_patch_path

_ALLOWED_EDIT_PREFIXES = (
    "worldState.overlay.",
    "position.",
    "pending",
    "focusMemory",
    "foreshadowState",
    "campaignProgress.",
    "party.",
    "contentExtensions",
    "entityRelations",
    "revealedSecrets",
)
_MEMORY_LIST_ITEM_SET_ROOTS = frozenset({"pending", "focusMemory", "foreshadowState"})
_ENTITY_RELATIONS_COLLECTIONS = frozenset({"entities", "relations"})


def apply_run_state_patch(run_state: dict, patch: dict, turn_seq: int | None = None) -> None:
    if not isinstance(patch, dict):
        return
    edits = patch.get("edits")
    if not isinstance(edits, list):
        edits = []
    for edit in edits:
        _apply_edit(run_state, edit)
    rule_trace = patch.get("ruleTrace")
    if isinstance(rule_trace, list):
        run_state.setdefault("ruleTraceLog", []).extend(
            _rule_trace_with_seq(rule_trace, turn_seq)
        )


def _rule_trace_with_seq(rule_trace: list, turn_seq: int | None) -> list:
    if turn_seq is None:
        return rule_trace
    entries = []
    for entry in rule_trace:
        if not isinstance(entry, dict):
            entries.append(entry)
            continue
        if isinstance(entry.get("seq"), int):
            entries.append(entry)
            continue
        with_seq = dict(entry)
        with_seq["seq"] = turn_seq
        entries.append(with_seq)
    return entries


def _apply_edit(run_state: dict, edit: dict) -> None:
    if not isinstance(edit, dict):
        return
    path = edit.get("path")
    op = edit.get("op")
    if not isinstance(path, str) or op not in {"add", "set"}:
        return
    if not _path_is_allowed(path):
        return
    parent, key = _resolve_parent(run_state, path)
    if parent is None:
        return
    if op == "set":
        if isinstance(parent, list) and not _is_list_item_set_allowed(path):
            return
        parent[key] = edit.get("value")
    elif op == "add":
        if not isinstance(parent, dict):
            return
        existing = parent.setdefault(key, [])
        if isinstance(existing, list):
            existing.append(edit.get("value"))


def _path_is_allowed(path: str) -> bool:
    if path.startswith("party["):
        return True
    return any(path == prefix or path.startswith(prefix) for prefix in _ALLOWED_EDIT_PREFIXES)


def _is_list_item_set_allowed(path: str) -> bool:
    parts = _parse_patch_path(path)
    if not parts:
        return False
    root = parts[0]
    if root in _MEMORY_LIST_ITEM_SET_ROOTS:
        return len(parts) == 2 and _list_index_from_path_part(parts[1]) is not None
    if root == "entityRelations":
        return (
            len(parts) == 3
            and parts[1] in _ENTITY_RELATIONS_COLLECTIONS
            and _list_index_from_path_part(parts[2]) is not None
        )
    return False


def _resolve_parent(root: dict, path: str) -> tuple[dict | list | None, str | int]:
    parts = _parse_patch_path(path)
    if not parts:
        return None, ""

    current = root
    for index, part in enumerate(parts[:-1]):
        if isinstance(current, dict):
            if not isinstance(part, str) or not part:
                return None, ""
            if part not in current:
                if _path_step_requires_existing_list(parts, index):
                    return None, ""
                current[part] = {}
            current = current[part]
            continue

        if isinstance(current, list):
            list_index = _list_index_from_path_part(part)
            if list_index is None or list_index >= len(current):
                return None, ""
            current = current[list_index]
            continue

        return None, ""

    if isinstance(current, list):
        list_index = _list_index_from_path_part(parts[-1])
        if list_index is None or list_index >= len(current):
            return None, ""
        return current, list_index
    if not isinstance(current, dict) or not isinstance(parts[-1], str):
        return None, ""
    return current, parts[-1]


def _path_step_requires_existing_list(parts: tuple[str | int, ...], index: int) -> bool:
    if index + 1 >= len(parts):
        return False
    return _list_index_from_path_part(parts[index + 1]) is not None


def _list_index_from_path_part(part: str | int) -> int | None:
    if isinstance(part, int):
        if part < 0:
            return None
        return part
    if isinstance(part, str) and part.isdigit():
        return int(part)
    return None
