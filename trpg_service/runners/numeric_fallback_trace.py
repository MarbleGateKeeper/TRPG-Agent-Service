from __future__ import annotations

from numbers import Integral
from typing import Any

from trpg_service.runners.numeric_fallback import (
    SeedMaterial,
    is_numeric_fallback_expression,
    resolve_numeric,
)
from trpg_service.runners.run_state_validation import _parse_patch_path


def replay_verified_numeric_fallback_trace(entry: dict) -> dict | None:
    if not isinstance(entry, dict):
        return None
    status = entry.get("status")
    if status not in {"fallback-resolved", "fallback-rejected"}:
        return None
    edit_path = _trace_path(entry.get("editPath"))
    if edit_path is None:
        return None
    expression = entry.get("expression")
    if not is_numeric_fallback_expression(expression):
        return None
    seed_material = _seed_material(entry.get("seedMaterial"), edit_path)
    if seed_material is None:
        return None
    routing_reason = (
        entry.get("routingReason")
        if isinstance(entry.get("routingReason"), str)
        else "no_rule_package_governs_path"
    )
    replay = resolve_numeric(
        expression,
        seed_material,
        routing_reason=routing_reason,
    )
    if entry.get("seed") != replay.seed:
        return None
    if status != replay.status:
        return None
    if not _rolls_match(entry.get("rolls"), replay.rolls):
        return None
    if status == "fallback-resolved":
        if not _is_int(entry.get("result")):
            return None
        if entry.get("result") != replay.result:
            return None
    elif entry.get("result") is not None:
        return None
    return replay.to_trace()


def verified_numeric_fallback_trace_paths(
    trace: list[dict],
    patch: dict | None,
) -> tuple[str, ...]:
    paths: list[str] = []
    for entry in trace:
        replayed = replay_verified_numeric_fallback_trace(entry)
        if replayed is None or replayed.get("status") != "fallback-resolved":
            continue
        edit_path = replayed["editPath"]
        if not _patch_value_matches_result(patch, edit_path, replayed.get("result")):
            continue
        if edit_path not in paths:
            paths.append(edit_path)
    return tuple(paths)


def _seed_material(value: Any, edit_path: str) -> SeedMaterial | None:
    if not isinstance(value, dict):
        return None
    if value.get("editPath") != edit_path:
        return None
    run_id = value.get("runId")
    turn_seq = value.get("turnSeq")
    nonce_index = value.get("nonceIndex")
    if not isinstance(run_id, str) or not run_id.strip():
        return None
    if not _is_int(turn_seq) or turn_seq < 0:
        return None
    if not _is_int(nonce_index) or nonce_index < 0:
        return None
    return SeedMaterial(
        run_id=run_id,
        turn_seq=turn_seq,
        edit_path=edit_path,
        nonce_index=nonce_index,
    )


def _patch_value_matches_result(
    patch: dict | None,
    edit_path: str,
    result: object,
) -> bool:
    if not _is_int(result):
        return False
    edits = patch.get("edits") if isinstance(patch, dict) else None
    if not isinstance(edits, list):
        return False
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        if edit.get("op") not in {"add", "set"}:
            continue
        if edit.get("path") != edit_path:
            continue
        value = edit.get("value")
        return _is_int(value) and value == result
    return False


def _trace_path(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if _parse_patch_path(value) is None:
        return None
    return value


def _rolls_match(value: object, rolls: tuple[int, ...]) -> bool:
    if not isinstance(value, list):
        return False
    if len(value) != len(rolls):
        return False
    return all(_is_int(item) and item == roll for item, roll in zip(value, rolls, strict=True))


def _is_int(value: object) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool)
