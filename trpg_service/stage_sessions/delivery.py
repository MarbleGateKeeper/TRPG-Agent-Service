from __future__ import annotations

import json
import re

from trpg_service.build_workbench.attention import normalize_attention_ref
from trpg_service.runners.tool_loop import strip_json_fence
from trpg_service.stage_sessions.types import StageSessionResult

_QQ_USER_ID_RE = re.compile(r"^\d{5,12}$")


def parse_delivery_result(text: str, workspace: dict) -> StageSessionResult | None:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    deliveries = parsed.get("deliveries")
    audit_events = parsed.get("auditEvents")
    if not isinstance(deliveries, list) and not isinstance(audit_events, list):
        return None

    public_replies: list[str] = []
    private_replies: list[tuple[str, str]] = []
    audit: list[dict] = []
    author_options: list[dict] = []
    public_attention_refs: list[dict] = []
    invalid_public_attention_ref = False
    seat_user_map = _workspace_seat_user_map(workspace)
    pc_seat_map = _workspace_pc_seat_map(workspace)

    if isinstance(deliveries, list):
        for delivery in deliveries:
            if not isinstance(delivery, dict):
                continue
            audience = _normalized_delivery_audience(
                delivery.get("audience") or delivery.get("kind")
            )
            body = _delivery_text(delivery)
            if not body:
                continue
            if audience == "public":
                public_replies.append(body)
                author_options.extend(
                    _delivery_author_options(delivery, len(author_options))
                )
                if "attentionRef" in delivery:
                    attention_ref = normalize_attention_ref(delivery.get("attentionRef"))
                    if attention_ref is None:
                        invalid_public_attention_ref = True
                        audit.append(
                            {
                                "kind": "invalid-attention-ref",
                                "reason": "invalid_public_reference",
                            }
                        )
                    else:
                        public_attention_refs.append(attention_ref)
            elif audience == "private":
                user_ids = _private_delivery_user_ids(
                    delivery,
                    seat_user_map=seat_user_map,
                    pc_seat_map=pc_seat_map,
                )
                if user_ids:
                    private_replies.extend((user_id, body) for user_id in user_ids)
                else:
                    audit.append(
                        {
                            "kind": "delivery-withheld",
                            "reason": "missing_private_target",
                            "audience": "private",
                            "text": body,
                        }
                    )
            elif audience == "audit":
                event = {"kind": "audit", "text": body}
                reason = delivery.get("reason")
                if isinstance(reason, str) and reason.strip():
                    event["reason"] = reason.strip()
                audit.append(event)

    if isinstance(audit_events, list):
        for event in audit_events:
            if isinstance(event, dict):
                audit.append(dict(event))
            elif isinstance(event, str) and event.strip():
                audit.append({"kind": "audit", "text": event.strip()})

    distinct_attention_refs = {
        reference["id"]: reference for reference in public_attention_refs
    }
    attention_ref = None
    if len(distinct_attention_refs) > 1:
        audit.append(
            {
                "kind": "invalid-attention-ref",
                "reason": "conflicting_public_references",
            }
        )
    elif len(distinct_attention_refs) == 1 and not invalid_public_attention_ref:
        attention_ref = next(iter(distinct_attention_refs.values()))

    return StageSessionResult(
        public_replies=public_replies,
        private_replies=private_replies,
        audit_events=audit,
        author_options=author_options,
        attention_ref=attention_ref,
    )


_MAX_AUTHOR_OPTIONS = 8


def _delivery_author_options(delivery: dict, offset: int) -> list[dict]:
    options = delivery.get("options")
    if not isinstance(options, list):
        return []
    collected: list[dict] = []
    for option in options:
        if offset + len(collected) >= _MAX_AUTHOR_OPTIONS:
            break
        entry = _author_option_entry(option, offset + len(collected) + 1)
        if entry is not None:
            collected.append(entry)
    return collected


def _author_option_entry(option, position: int) -> dict | None:
    if isinstance(option, str):
        label = option.strip()
        if not label:
            return None
        return {"id": f"opt-{position}", "label": label}
    if not isinstance(option, dict):
        return None
    label = option.get("label")
    if not isinstance(label, str) or not label.strip():
        return None
    option_id = option.get("id")
    entry = {
        "id": option_id.strip()
        if isinstance(option_id, str) and option_id.strip()
        else f"opt-{position}",
        "label": label.strip(),
    }
    hint = option.get("hint")
    if isinstance(hint, str) and hint.strip():
        entry["hint"] = hint.strip()
    return entry


def _normalized_delivery_audience(value) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "table-public": "public",
        "group": "public",
        "public-reply": "public",
        "seat-private": "private",
        "private-seat": "private",
        "private-reply": "private",
        "dm": "private",
        "direct": "private",
        "audit-only": "audit",
        "gm-only": "audit",
        "gm": "audit",
        "host": "audit",
        "internal": "audit",
    }
    return aliases.get(normalized, normalized)


def _delivery_text(delivery: dict) -> str:
    text = delivery.get("text")
    if not isinstance(text, str):
        return ""
    return text.strip()


def _private_delivery_user_ids(
    delivery: dict,
    seat_user_map: dict[str, str],
    pc_seat_map: dict[str, str],
) -> list[str]:
    user_ids = [
        value
        for value in _target_values(
            delivery.get("userId")
            or delivery.get("userIds")
            or delivery.get("platformUserId")
            or delivery.get("platformUserIds")
            or delivery.get("qqUserId")
            or delivery.get("qqUserIds")
            or delivery.get("targetUserId")
            or delivery.get("targetUserIds")
        )
        if _QQ_USER_ID_RE.fullmatch(value)
    ]
    for seat_id in _delivery_seat_ids(delivery):
        if user_id := seat_user_map.get(seat_id):
            user_ids.append(user_id)
    for pc_id in _delivery_pc_ids(delivery):
        seat_id = pc_seat_map.get(pc_id)
        if seat_id is not None and (user_id := seat_user_map.get(seat_id)):
            user_ids.append(user_id)
    return list(dict.fromkeys(user_ids))


def _delivery_seat_ids(delivery: dict) -> list[str]:
    return _target_values(
        delivery.get("seatId")
        or delivery.get("seatIds")
        or delivery.get("seatKey")
        or delivery.get("seatKeys")
        or delivery.get("seat")
        or delivery.get("seats")
        or delivery.get("targetSeat")
        or delivery.get("targetSeats")
    )


def _delivery_pc_ids(delivery: dict) -> list[str]:
    return _target_values(
        delivery.get("pcId")
        or delivery.get("pcIds")
        or delivery.get("characterId")
        or delivery.get("characterIds")
    )


def _target_values(value) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [
        str(item).strip()
        for item in value
        if str(item).strip()
    ]


def _workspace_seat_user_map(workspace: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for container in _stage_workspace_containers(workspace):
        bindings = container.get("seatBindings")
        if isinstance(bindings, list):
            for binding in bindings:
                if not isinstance(binding, dict):
                    continue
                platform = binding.get("platform")
                if isinstance(platform, str) and platform and platform != "napcat":
                    continue
                seat_id = _string_value(
                    binding.get("seatId") or binding.get("seatKey")
                )
                user_id = _string_value(
                    binding.get("userId")
                    or binding.get("platformUserId")
                    or binding.get("qqUserId")
                )
                if seat_id and user_id:
                    mapping[seat_id] = user_id
        elif isinstance(bindings, dict):
            for user_id, seat_id in bindings.items():
                clean_user_id = _string_value(user_id)
                clean_seat_id = _string_value(seat_id)
                if clean_user_id and clean_seat_id:
                    mapping[clean_seat_id] = clean_user_id
    return mapping


def _workspace_pc_seat_map(workspace: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for container in _stage_workspace_containers(workspace):
        for seat in container.get("seatDrafts") or []:
            if not isinstance(seat, dict):
                continue
            pc_id = _string_value(seat.get("pcId"))
            seat_id = _string_value(seat.get("seatId") or seat.get("seatKey"))
            if pc_id and seat_id:
                mapping[pc_id] = seat_id
        context = container.get("preparedBundleContext")
        if isinstance(context, dict):
            session = context.get("session")
            if isinstance(session, dict):
                for seat in session.get("seats") or []:
                    if not isinstance(seat, dict):
                        continue
                    pc_id = _string_value(seat.get("pcId"))
                    seat_id = _string_value(seat.get("seatId") or seat.get("seatKey"))
                    if pc_id and seat_id:
                        mapping[pc_id] = seat_id
    return mapping


def _stage_workspace_containers(workspace: dict) -> list[dict]:
    containers = []
    for key in ("prepareWorkspace", "runWorkspace"):
        value = workspace.get(key)
        if isinstance(value, dict):
            containers.append(value)
    return containers


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
