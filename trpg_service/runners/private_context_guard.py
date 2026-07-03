from __future__ import annotations

from collections.abc import Iterable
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
) -> RunTurnOutput:
    terms = _compiled_private_context_terms(private_context)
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

    if not blocked:
        return output
    return RunTurnOutput(
        envelopes=checked_envelopes,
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
) -> tuple[CompiledSafetyTerm, ...]:
    if not isinstance(private_context, dict):
        return ()
    return tuple(
        term
        for term in (
            compile_safety_term(fragment)
            for fragment in _private_context_fragments(private_context)
        )
        if term.literals
    )


def _text_leaks_private_context(
    text: str,
    terms: tuple[CompiledSafetyTerm, ...],
) -> bool:
    normalized = nfkc_normalize(text)
    return any(term_matches(normalized, term) for term in terms)


def _private_context_fragments(private_context: dict) -> tuple[str, ...]:
    fragments: list[str] = []
    for value in _private_string_values(private_context):
        fragments.extend(_fragments_from_string(value))
    return tuple(dict.fromkeys(fragments))


def _private_string_values(value: Any, *, key: str | None = None) -> Iterable[str]:
    if key in _SKIPPED_PRIVATE_CONTEXT_KEYS:
        return
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            yield from _private_string_values(
                child_value,
                key=child_key if isinstance(child_key, str) else None,
            )
        return
    if isinstance(value, list):
        for item in value:
            yield from _private_string_values(item)


def _fragments_from_string(text: str) -> list[str]:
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
        if _is_meaningful_private_fragment(candidate)
    ]


def _is_meaningful_private_fragment(text: str) -> bool:
    return len(str(nfkc_normalize(text))) >= _MIN_PRIVATE_FRAGMENT_CHARS
