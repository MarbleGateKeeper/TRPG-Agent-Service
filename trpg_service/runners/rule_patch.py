from trpg_service.runners.rule_routing import successful_rule_trace_paths


def merge_rule_tool_patch(
    model_patch: dict | None,
    tool_results: list[dict],
) -> dict | None:
    rule_patch = _patch_from_rule_tool_results(tool_results)
    if model_patch is None:
        return rule_patch
    if rule_patch is None:
        return model_patch
    merged: dict = dict(model_patch)
    merged_edits = _merged_patch_list(model_patch, rule_patch, "edits")
    if merged_edits:
        merged["edits"] = merged_edits
    merged_rule_trace = _merged_patch_list(model_patch, rule_patch, "ruleTrace")
    if merged_rule_trace:
        merged["ruleTrace"] = merged_rule_trace
    return merged


def _merged_patch_list(model_patch: dict, rule_patch: dict, key: str) -> list:
    merged = []
    model_value = model_patch.get(key)
    if isinstance(model_value, list):
        merged.extend(model_value)
    rule_value = rule_patch.get(key)
    if isinstance(rule_value, list):
        merged.extend(rule_value)
    return merged


def _patch_from_rule_tool_results(tool_results: list[dict]) -> dict | None:
    edits = []
    rule_trace = []
    for tool_result in tool_results:
        if not _is_successful_rule_tool_result(tool_result):
            continue
        result = tool_result.get("result")
        if not isinstance(result, dict):
            continue
        safe_edits = _safe_rule_edits(result.get("edits"))
        edits.extend(safe_edits)
        trace_entry = _safe_rule_trace_entry(
            tool_result,
            result.get("trace"),
            paths=successful_rule_trace_paths(tool_results=[tool_result]),
        )
        if trace_entry is not None:
            rule_trace.append(trace_entry)
    if not edits and not rule_trace:
        return None
    patch: dict = {}
    if edits:
        patch["edits"] = edits
    if rule_trace:
        patch["ruleTrace"] = rule_trace
    return patch


def _is_successful_rule_tool_result(tool_result: dict) -> bool:
    return (
        isinstance(tool_result, dict)
        and tool_result.get("tool") == "resolve_rule"
        and tool_result.get("status") == "ok"
    )


def _safe_rule_edits(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    edits = []
    for edit in value:
        if not isinstance(edit, dict):
            continue
        op = edit.get("op")
        path = edit.get("path")
        if op not in {"add", "set"} or not isinstance(path, str) or not path.strip():
            continue
        edits.append(
            {
                "op": op,
                "path": path,
                "value": edit.get("value"),
            }
        )
    return edits


def _safe_rule_trace_entry(
    tool_result: dict,
    value,
    *,
    paths: frozenset[str] = frozenset(),
) -> dict | None:
    if not isinstance(value, (dict, list)):
        return None
    entry: dict = {
        "requestId": tool_result.get("requestId"),
        "rulePackId": tool_result.get("package"),
    }
    if isinstance(value, dict):
        rule_ref = value.get("ruleRef")
        if isinstance(rule_ref, str) and rule_ref.strip():
            entry["ruleRef"] = rule_ref
        trace = value.get("trace", value)
        if isinstance(trace, (dict, list)):
            entry["trace"] = trace
    else:
        entry["trace"] = value
    if "ruleRef" not in entry:
        entry["ruleRef"] = str(tool_result.get("requestId") or "resolve_rule")
    if paths:
        entry["paths"] = sorted(paths)
    return {
        key: item
        for key, item in entry.items()
        if isinstance(item, (dict, list)) or isinstance(item, str) and item
    }
