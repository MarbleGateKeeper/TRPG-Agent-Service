import json

from trpg_service.floor.audience import AudienceEnvelope, parse_audience_text
from trpg_service.floor.seat_authorization import (
    seat_authorization_from_contexts,
    seat_authorization_with_known_seats,
)
from trpg_service.runners.rule_patch import merge_rule_tool_patch
from trpg_service.runners.run_turn_output import RunTurnOutput, split_run_state_patch
from trpg_service.runners.tool_loop import strip_json_fence


def parse_run_turn_output(
    text: str,
    prepared_contexts: list | None = None,
    tool_results: list[dict] | None = None,
    pc_id_to_seat_key: dict[str, str] | None = None,
    private_owner_seat_id: str | None = None,
) -> RunTurnOutput:
    private_owner_seat_id = _normalized_private_owner_seat_id(private_owner_seat_id)
    seat_authorization = (
        seat_authorization_from_contexts(prepared_contexts)
        if prepared_contexts is not None
        else None
    )
    if private_owner_seat_id is not None:
        seat_authorization = _seat_authorization_with_private_owner_fallback(
            seat_authorization,
            private_owner_seat_id,
        )
    structured = _parse_structured_output(
        text,
        pc_id_to_seat_key={
            **_pc_id_to_seat_key(prepared_contexts or []),
            **(pc_id_to_seat_key or {}),
        },
        private_owner_seat_id=private_owner_seat_id,
    )
    if structured is not None:
        patch = merge_rule_tool_patch(structured.run_state_patch, tool_results or [])
        return RunTurnOutput(
            envelopes=structured.envelopes,
            seat_authorization=seat_authorization,
            run_state_patch=patch,
            numeric_fallback_trace=list(structured.numeric_fallback_trace),
        )
    visible_text, patch = split_run_state_patch(text)
    patch = merge_rule_tool_patch(patch, tool_results or [])
    return RunTurnOutput(
        envelopes=_stamp_private_owner_seat(
            parse_audience_text(visible_text),
            private_owner_seat_id,
        ),
        seat_authorization=seat_authorization,
        run_state_patch=patch,
    )


def _parse_structured_output(
    text: str,
    pc_id_to_seat_key: dict[str, str] | None = None,
    private_owner_seat_id: str | None = None,
) -> RunTurnOutput | None:
    try:
        parsed = json.loads(strip_json_fence(text))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    deliveries = parsed.get("deliveries")
    if not isinstance(deliveries, list):
        return None
    patch = parsed.get("runStatePatch")
    if patch is not None and not isinstance(patch, dict):
        patch = None
    return RunTurnOutput(
        envelopes=_structured_deliveries_to_envelopes(
            deliveries,
            pc_id_to_seat_key=pc_id_to_seat_key or {},
            private_owner_seat_id=private_owner_seat_id,
        ),
        run_state_patch=patch,
    )


def _structured_deliveries_to_envelopes(
    deliveries: list,
    pc_id_to_seat_key: dict[str, str] | None = None,
    private_owner_seat_id: str | None = None,
) -> list[AudienceEnvelope]:
    pc_id_to_seat_key = pc_id_to_seat_key or {}
    envelopes: list[AudienceEnvelope] = []
    for delivery in deliveries:
        if not isinstance(delivery, dict):
            continue
        audience = _normalized_audience(delivery.get("audience") or delivery.get("kind"))
        text = str(delivery.get("text") or "").strip()
        seat_keys = _structured_seat_keys(delivery, pc_id_to_seat_key)
        if not audience and seat_keys:
            audience = "private"
        if audience == "public":
            if text:
                envelopes.append(AudienceEnvelope(kind="public", text=text))
        elif audience == "private":
            if text and seat_keys:
                envelopes.append(
                    AudienceEnvelope(
                        kind="private",
                        text=text,
                        seat_keys=seat_keys,
                        owner_seat_id=private_owner_seat_id,
                    )
                )
            elif text:
                envelopes.append(
                    AudienceEnvelope(
                        kind="private",
                        text=text,
                        seat_keys=[],
                        owner_seat_id=private_owner_seat_id,
                    )
                )
        elif audience == "gm-only":
            if text:
                envelopes.append(AudienceEnvelope(kind="gm-only", text=text))
        elif audience == "wait":
            envelopes.append(AudienceEnvelope(control="wait", seat_keys=seat_keys))
        elif audience == "turn-finished":
            envelopes.append(AudienceEnvelope(control="turn-finished"))
        elif audience == "phase-finished":
            envelopes.append(AudienceEnvelope(control="phase-finished"))
    return envelopes


def _stamp_private_owner_seat(
    envelopes: list[AudienceEnvelope],
    private_owner_seat_id: str | None,
) -> list[AudienceEnvelope]:
    if private_owner_seat_id is None:
        return envelopes
    stamped: list[AudienceEnvelope] = []
    for envelope in envelopes:
        if envelope.kind != "private":
            stamped.append(envelope)
            continue
        stamped.append(
            AudienceEnvelope(
                kind=envelope.kind,
                text=envelope.text,
                seat_keys=envelope.seat_keys,
                control=envelope.control,
                owner_content=envelope.owner_content,
                owner_seat_id=private_owner_seat_id,
            )
        )
    return stamped


def _normalized_audience(value) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip().casefold().replace("_", "-")
    aliases = {
        "table-public": "public",
        "group": "public",
        "seat-private": "private",
        "private-seat": "private",
        "audit": "gm-only",
        "audit-only": "gm-only",
        "gm": "gm-only",
        "host": "gm-only",
        "finish-turn": "turn-finished",
        "turn-finish": "turn-finished",
        "finish-phase": "phase-finished",
        "phase-finish": "phase-finished",
    }
    return aliases.get(normalized, normalized)


def _structured_seat_keys(
    delivery: dict,
    pc_id_to_seat_key: dict[str, str] | None = None,
) -> list[str]:
    pc_id_to_seat_key = pc_id_to_seat_key or {}
    value = (
        delivery.get("seatKeys")
        or delivery.get("seat_keys")
        or delivery.get("seats")
        or delivery.get("seat")
        or delivery.get("seatKey")
        or delivery.get("seat_key")
        or delivery.get("target")
        or delivery.get("targets")
        or delivery.get("recipient")
        or delivery.get("recipients")
        or delivery.get("to")
    )
    seat_keys = _target_values_to_seat_keys(value)
    pc_targets = _target_values_to_pc_ids(
        delivery.get("pcId")
        or delivery.get("pcIds")
        or delivery.get("pc_id")
        or delivery.get("pc_ids")
        or (
            delivery.get("audience")
            if isinstance(delivery.get("audience"), list)
            else None
        )
    )
    for pc_id in pc_targets:
        seat_key = pc_id_to_seat_key.get(pc_id)
        if seat_key is not None:
            seat_keys.append(seat_key)
    return list(dict.fromkeys(seat_keys))


def _target_values_to_seat_keys(value) -> list[str]:
    values = _target_values(value)
    return [target for target in values if target.startswith("s")]


def _target_values_to_pc_ids(value) -> list[str]:
    values = _target_values(value)
    return [target for target in values if target.startswith("pc")]


def _target_values(value) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _normalized_private_owner_seat_id(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _seat_authorization_with_private_owner_fallback(
    seat_authorization,
    private_owner_seat_id: str,
):
    if (
        seat_authorization is not None
        and (seat_authorization.known_seats or seat_authorization.owners_by_content)
    ):
        return seat_authorization
    return seat_authorization_with_known_seats(
        seat_authorization,
        [private_owner_seat_id],
    )


def _pc_id_to_seat_key(prepared_contexts: list) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for context in prepared_contexts:
        session = getattr(context, "session", None)
        if not isinstance(session, dict):
            continue
        seats = session.get("seats")
        if not isinstance(seats, list):
            continue
        for seat in seats:
            if not isinstance(seat, dict):
                continue
            pc_id = seat.get("pcId")
            seat_id = seat.get("seatId")
            if isinstance(pc_id, str) and isinstance(seat_id, str):
                mapping[pc_id] = seat_id
    return mapping
