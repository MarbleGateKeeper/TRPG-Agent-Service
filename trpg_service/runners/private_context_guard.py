from __future__ import annotations

from collections.abc import Iterable
import json
import re
from typing import Any

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.run_turn_output import RunTurnOutput
from trpg_service.runners.safety_matching import (
    CompiledSafetyTerm,
    compile_safety_term,
    nfkc_normalize,
    term_matches,
)


PRIVATE_CONTEXT_LEAK_MESSAGE = (
    "Private-context output withheld for seat privacy."
)
_MIN_PRIVATE_FRAGMENT_CHARS = 8
_MIN_SENSITIVE_FIELD_FRAGMENT_CHARS = 2
_SENSITIVE_PRIVATE_CONTEXT_KEYS = frozenset(
    {
        "goal",
        "hiddenRole",
        "privateSafety",
        "seatNotes",
        "secretObjective",
        "winsIf",
    }
)
_SKIPPED_PRIVATE_CONTEXT_KEYS = frozenset(
    {
        "memberId",
        "pcId",
        "pcIds",
        "seat",
        "seatId",
        "seatKey",
        "seatKeys",
    }
)


def apply_private_context_leak_gate(
    output: RunTurnOutput,
    *,
    private_context: dict | None,
    revealed: tuple[str, ...] = (),
) -> RunTurnOutput:
    terms = _compiled_private_context_terms(private_context, revealed=revealed)
    if not terms:
        return output

    checked_envelopes: list[AudienceEnvelope] = []
    blocked = False
    for envelope in output.envelopes:
        if envelope.kind in {"public", "gm-only"} and _text_leaks_private_context(
            envelope.text,
            terms,
        ):
            checked_envelopes.append(
                AudienceEnvelope(
                    kind="gm-only",
                    text=PRIVATE_CONTEXT_LEAK_MESSAGE,
                    control=envelope.control,
                )
            )
            blocked = True
        else:
            checked_envelopes.append(envelope)

    blocked = blocked or _payload_leaks_private_context(
        output.run_state_patch,
        terms,
    )
    blocked = blocked or _payload_leaks_private_context(
        output.numeric_fallback_trace,
        terms,
    )

    if not blocked:
        return output
    return RunTurnOutput(
        envelopes=[
            AudienceEnvelope(
                kind="gm-only",
                text=PRIVATE_CONTEXT_LEAK_MESSAGE,
            )
        ],
        seat_authorization=output.seat_authorization,
        run_state_patch=None,
        numeric_fallback_trace=[],
        safety_blocked=output.safety_blocked,
        safety_reason=output.safety_reason,
        run_state_invariant_context=output.run_state_invariant_context,
        runtime_context_diagnostics=output.runtime_context_diagnostics,
    )


def _compiled_private_context_terms(
    private_context: dict | None,
    *,
    revealed: tuple[str, ...] = (),
) -> tuple[CompiledSafetyTerm, ...]:
    if not isinstance(private_context, dict):
        return ()
    revealed_terms = _normalized_revealed_terms(revealed)
    return tuple(
        term
        for term in (
            compile_safety_term(fragment)
            for fragment in _private_context_fragments(private_context)
            if not _fragment_is_revealed(fragment, revealed_terms)
        )
        if term.literals
    )


def _normalized_revealed_terms(revealed: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        normalized
        for normalized in (
            nfkc_normalize(item).strip()
            for item in revealed
            if isinstance(item, str)
        )
        if normalized
    )


def _fragment_is_revealed(fragment: str, revealed_terms: tuple[str, ...]) -> bool:
    normalized = nfkc_normalize(fragment).strip()
    return any(
        normalized == revealed
        or normalized in revealed
        or revealed in normalized
        for revealed in revealed_terms
    )


def _text_leaks_private_context(
    text: str,
    terms: tuple[CompiledSafetyTerm, ...],
) -> bool:
    normalized = nfkc_normalize(text)
    return any(term_matches(normalized, term) for term in terms)


def _payload_leaks_private_context(
    payload: Any,
    terms: tuple[CompiledSafetyTerm, ...],
) -> bool:
    if payload is None:
        return False
    try:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError, OverflowError):
        text = str(payload)
    return _text_leaks_private_context(text, terms)


def _private_context_fragments(private_context: dict) -> tuple[str, ...]:
    fragments: list[str] = []
    for value, sensitive in _private_string_values(private_context):
        fragments.extend(_fragments_from_string(value, sensitive=sensitive))
    return tuple(dict.fromkeys(fragments))


def _private_string_values(
    value: Any,
    *,
    key: str | None = None,
    sensitive: bool = False,
) -> Iterable[tuple[str, bool]]:
    if key in _SKIPPED_PRIVATE_CONTEXT_KEYS:
        return
    sensitive = sensitive or key in _SENSITIVE_PRIVATE_CONTEXT_KEYS
    if isinstance(value, str):
        yield value, sensitive
        return
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            yield from _private_string_values(
                child_value,
                key=child_key if isinstance(child_key, str) else None,
                sensitive=sensitive,
            )
        return
    if isinstance(value, list):
        for item in value:
            yield from _private_string_values(item, sensitive=sensitive)


def _fragments_from_string(text: str, *, sensitive: bool) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    candidates = [stripped]
    candidates.extend(
        part.strip()
        for part in re.split(r"[\r\n。！？!?；;]+", stripped)
        if part.strip()
    )
    candidates.extend(
        part.strip(" ,，。.!！?？;；:：()[]{}<>《》\"'")
        for part in stripped.split()
        if "_" in part
    )
    return [
        candidate
        for candidate in dict.fromkeys(candidates)
        if _is_meaningful_private_fragment(candidate, sensitive=sensitive)
    ]


def _is_meaningful_private_fragment(text: str, *, sensitive: bool) -> bool:
    normalized = str(nfkc_normalize(text))
    if len(normalized) >= _MIN_PRIVATE_FRAGMENT_CHARS:
        return True
    if not sensitive or len(normalized) < _MIN_SENSITIVE_FIELD_FRAGMENT_CHARS:
        return False
    return _contains_cjk(normalized) or _contains_high_signal_ascii(normalized)


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= character <= "\u9fff" for character in text)


def _contains_high_signal_ascii(text: str) -> bool:
    return bool(re.search(r"[a-z]", text) and re.search(r"[0-9_-]", text))
