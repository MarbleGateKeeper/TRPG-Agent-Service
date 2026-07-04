def safety_source_event_ids(request: dict, workspace: dict) -> list[str]:
    source_event_ids = _string_list(request.get("sourceEventIds"))
    if source_event_ids:
        return source_event_ids
    runtime_context = workspace.get("_runtimeContext")
    if isinstance(runtime_context, dict):
        message_id = _request_string(runtime_context, "messageId")
        if message_id is not None:
            return [message_id]
    return []


def safety_request_is_private(request: dict, workspace: dict) -> bool:
    visibility = (
        _request_string(request, "visibility")
        or _request_string(request, "audience")
        or _request_string(request, "privacy")
    )
    if visibility is not None:
        return visibility.casefold().replace("_", "-") in {
            "private",
            "seat-private",
            "dm",
            "direct",
        }
    runtime_context = workspace.get("_runtimeContext")
    return (
        isinstance(runtime_context, dict)
        and _request_string(runtime_context, "scope") == "private"
    )


def save_private_safety_terms(
    request: dict,
    workspace: dict,
    prepare_workspace: dict,
    *,
    lines: list[str],
    veils: list[str],
    no_concerns: bool = False,
    source_event_ids: list[str],
) -> dict:
    user_id = (
        _request_string(request, "userId")
        or _request_string(request, "platformUserId")
        or _request_string(request, "qqUserId")
        or _runtime_user_id(workspace)
    )
    seat = (
        _request_string(request, "seat")
        or _request_string(request, "seatId")
        or _request_string(request, "seatKey")
        or _seat_for_user(prepare_workspace, user_id)
    )
    safety = prepare_workspace.setdefault("safetyDraft", {})
    entry = {
        "seat": seat,
        "userId": user_id,
        "lines": lines,
        "veils": veils,
        "noConcerns": True if no_concerns else None,
        "sourceEventIds": source_event_ids,
    }
    private_terms = safety.setdefault("privateTerms", [])
    _upsert_private_term(private_terms, entry)
    safety["sourceEventIds"] = _merged_unique(
        _string_list(safety.get("sourceEventIds")),
        source_event_ids,
    )
    return {
        "ok": True,
        "safetyDraft": {
            "privateTermCount": len(private_terms),
            "sourceEventIds": _string_list(safety.get("sourceEventIds")),
        },
    }


def session_safety_from_workspace_safety(
    base_safety: dict,
    prepare_workspace: dict,
) -> tuple[dict, dict | None]:
    safety: dict = {}
    stop_signal = _request_string(base_safety, "stopSignal")
    if stop_signal is not None:
        safety["stopSignal"] = stop_signal
    lines = _string_list(base_safety.get("lines"))
    if lines:
        safety["lines"] = lines
    veils = _string_list(base_safety.get("veils"))
    if veils:
        safety["veils"] = veils

    per_player_by_seat: dict[str, dict] = {}
    for entry in base_safety.get("perPlayer") or []:
        if not isinstance(entry, dict):
            continue
        seat = _request_string(entry, "seat")
        if seat is None:
            continue
        per_player_by_seat[seat] = _without_empty(
            {
                "seat": seat,
                "lines": _string_list(entry.get("lines")),
                "veils": _string_list(entry.get("veils")),
                "noConcerns": True if entry.get("noConcerns") is True else None,
            }
        )

    for private_term in private_safety_terms(prepare_workspace):
        seat = _request_string(private_term, "seat")
        if seat is None:
            error = {
                "ok": False,
                "reason": "unresolved_private_safety_terms",
            }
            user_id = _request_string(private_term, "userId")
            if user_id is not None:
                error["userId"] = user_id
            return safety, error
        per_player = per_player_by_seat.setdefault(seat, {"seat": seat})
        per_player["lines"] = _merged_unique(
            _string_list(per_player.get("lines")),
            _string_list(private_term.get("lines")),
        )
        per_player["veils"] = _merged_unique(
            _string_list(per_player.get("veils")),
            _string_list(private_term.get("veils")),
        )
        if private_term.get("noConcerns") is True and not (
            _string_list(private_term.get("lines"))
            or _string_list(private_term.get("veils"))
        ):
            per_player["noConcerns"] = True
        if _string_list(per_player.get("lines")) or _string_list(per_player.get("veils")):
            per_player.pop("noConcerns", None)

    per_player_entries = [
        _without_empty(per_player)
        for per_player in per_player_by_seat.values()
    ]
    if per_player_entries:
        safety["perPlayer"] = per_player_entries
    return safety, None


def private_safety_terms(prepare_workspace: dict) -> list[dict]:
    safety = prepare_workspace.get("safetyDraft")
    if not isinstance(safety, dict):
        return []
    return [
        term
        for term in safety.get("privateTerms") or []
        if isinstance(term, dict)
    ]


def missing_private_safety_term_error(
    prepare_workspace: dict,
    session_safety: dict,
) -> dict | None:
    per_player_by_seat = {
        entry["seat"]: entry
        for entry in session_safety.get("perPlayer") or []
        if isinstance(entry, dict) and isinstance(entry.get("seat"), str)
    }
    for private_term in private_safety_terms(prepare_workspace):
        seat = _request_string(private_term, "seat")
        if seat is None:
            error = {"reason": "unresolved_private_safety_terms"}
            user_id = _request_string(private_term, "userId")
            if user_id is not None:
                error["userId"] = user_id
            return error
        per_player = per_player_by_seat.get(seat)
        if per_player is None:
            return {"reason": "missing_private_safety_term", "seat": seat}
        for key in ("lines", "veils"):
            expected = set(_string_list(private_term.get(key)))
            actual = set(_string_list(per_player.get(key)))
            if not expected <= actual:
                return {"reason": "missing_private_safety_term", "seat": seat}
        if private_term.get("noConcerns") is True and per_player.get("noConcerns") is not True:
            return {"reason": "missing_private_safety_term", "seat": seat}
    return None


def redacted_private_safety_terms(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    redacted = []
    for term in value:
        if not isinstance(term, dict):
            continue
        entry = _without_empty(
            {
                "seat": _request_string(term, "seat"),
                "userId": _request_string(term, "userId"),
                "lineCount": len(_string_list(term.get("lines"))),
                "veilCount": len(_string_list(term.get("veils"))),
                "noConcerns": True if term.get("noConcerns") is True else None,
                "sourceEventIds": _string_list(term.get("sourceEventIds")),
            }
        )
        if entry:
            redacted.append(entry)
    return redacted


def _runtime_user_id(workspace: dict) -> str | None:
    runtime_context = workspace.get("_runtimeContext")
    if not isinstance(runtime_context, dict):
        return None
    return _request_string(runtime_context, "userId")


def _seat_for_user(prepare_workspace: dict, user_id: str | None) -> str | None:
    if user_id is None:
        return None
    for binding in prepare_workspace.get("seatBindings") or []:
        if not isinstance(binding, dict):
            continue
        if _request_string(binding, "userId") != user_id:
            continue
        return _request_string(binding, "seatId") or _request_string(binding, "seatKey")
    return None


def _upsert_private_term(items: list, entry: dict) -> None:
    seat = _request_string(entry, "seat")
    user_id = _request_string(entry, "userId")
    stored = _without_empty(entry)
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        item_seat = _request_string(item, "seat")
        item_user = _request_string(item, "userId")
        same_seat = seat is not None and item_seat == seat
        same_user = user_id is not None and item_user == user_id
        if same_seat or same_user:
            merged = {
                **item,
                **stored,
                "lines": _merged_unique(
                    _string_list(item.get("lines")),
                    _string_list(stored.get("lines")),
                ),
                "veils": _merged_unique(
                    _string_list(item.get("veils")),
                    _string_list(stored.get("veils")),
                ),
                "sourceEventIds": _merged_unique(
                    _string_list(item.get("sourceEventIds")),
                    _string_list(stored.get("sourceEventIds")),
                ),
            }
            if stored.get("noConcerns") is True:
                merged["noConcerns"] = True
            if _string_list(stored.get("lines")) or _string_list(stored.get("veils")):
                merged.pop("noConcerns", None)
            items[index] = _without_empty(merged)
            return
    items.append(stored)


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _merged_unique(existing: list[str], incoming: list[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *incoming]))


def _without_empty(value: dict) -> dict:
    return {
        key: item
        for key, item in value.items()
        if item is not None and item != [] and item != {}
    }
