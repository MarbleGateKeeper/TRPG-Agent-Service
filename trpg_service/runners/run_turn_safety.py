from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.safety_matching import (
    CompiledSafetyTerm,
    compile_safety_term,
    nfkc_normalize,
    term_matches,
)
from trpg_service.runners.run_turn_output import RunTurnOutput


_LINE_SAFETY_MESSAGE = (
    "\u5b89\u5168\u7ea6\u5b9a\u6321\u4f4f\u4e86\u8fd9\u6bb5\u5448\u73b0\u3002"
    "\u6211\u5148\u505c\u5728\u8fd9\u91cc\uff0c\u8bf7\u5927\u5bb6\u786e\u8ba4\u8981"
    "\u8df3\u8fc7\u3001\u6de1\u51fa\uff0c\u8fd8\u662f\u6539\u5199\u8fd9\u4e00\u6bb5\u3002"
)
_VEIL_SAFETY_MESSAGE = (
    "\u8fd9\u90e8\u5206\u6309\u5b89\u5168\u7ea6\u5b9a\u6de1\u51fa\u5904\u7406\u3002"
    "\u6211\u4eec\u628a\u955c\u5934\u79fb\u5f00\uff0c\u53ea\u4fdd\u7559\u5fc5\u8981\u540e\u679c\u3002"
)


class SafetyTerms:
    def __init__(
        self,
        lines: list[str] | None = None,
        veils: list[str] | None = None,
        patterns: list[dict] | None = None,
    ):
        self.lines = _compile_terms(lines or [])
        self.veils = _compile_terms(veils or [])
        for pattern in _pattern_list(patterns):
            compiled = compile_safety_term(pattern)
            if not compiled.literals:
                continue
            target = pattern.get("target")
            if target in {"line", "lines"}:
                self.lines.append(compiled)
            elif target in {"veil", "veils"}:
                self.veils.append(compiled)


def safety_terms_from_contexts(prepared_contexts: list) -> SafetyTerms:
    lines: list[str] = []
    veils: list[str] = []
    patterns: list[dict] = []
    for context in prepared_contexts:
        run_state_safety = _run_state_safety(context)
        if run_state_safety is not None:
            has_public_terms = _extend_public_safety_terms(
                run_state_safety,
                lines,
                veils,
                patterns,
            )
            legacy_safety = _context_session_safety(context)
            if legacy_safety is not None:
                if has_public_terms:
                    _extend_per_player_safety_terms(
                        legacy_safety,
                        lines,
                        veils,
                        patterns,
                    )
                else:
                    _extend_legacy_safety_terms(legacy_safety, lines, veils, patterns)
            continue
        safety = _context_session_safety(context)
        if not isinstance(safety, dict):
            continue
        _extend_legacy_safety_terms(safety, lines, veils, patterns)
    return SafetyTerms(lines=lines, veils=veils, patterns=patterns)


def apply_safety_gate(
    output: RunTurnOutput,
    safety_terms: SafetyTerms,
) -> RunTurnOutput:
    if not safety_terms.lines and not safety_terms.veils:
        return output
    checked_envelopes: list[AudienceEnvelope] = []
    safety_reason: str | None = None
    for envelope in output.envelopes:
        checked, blocked_reason = _safety_checked_envelope(envelope, safety_terms)
        checked_envelopes.append(checked)
        safety_reason = safety_reason or blocked_reason
    return RunTurnOutput(
        envelopes=checked_envelopes,
        seat_authorization=output.seat_authorization,
        run_state_patch=None if safety_reason is not None else output.run_state_patch,
        numeric_fallback_trace=(
            [] if safety_reason is not None else list(output.numeric_fallback_trace)
        ),
        safety_blocked=safety_reason is not None,
        safety_reason=safety_reason,
        run_state_invariant_context=output.run_state_invariant_context,
        runtime_context_diagnostics=output.runtime_context_diagnostics,
    )


def _safety_checked_envelope(
    envelope: AudienceEnvelope,
    safety_terms: SafetyTerms,
) -> tuple[AudienceEnvelope, str | None]:
    if envelope.kind not in {"public", "private"}:
        return envelope, None
    normalized = nfkc_normalize(envelope.text)
    if any(term_matches(normalized, term) for term in safety_terms.lines):
        return (
            AudienceEnvelope(
                kind=envelope.kind,
                text=_LINE_SAFETY_MESSAGE,
                seat_keys=envelope.seat_keys,
                control=envelope.control,
                owner_content=envelope.owner_content,
                owner_seat_id=envelope.owner_seat_id,
            ),
            "session-safety-line",
        )
    if any(term_matches(normalized, term) for term in safety_terms.veils):
        return (
            AudienceEnvelope(
                kind=envelope.kind,
                text=_VEIL_SAFETY_MESSAGE,
                seat_keys=envelope.seat_keys,
                control=envelope.control,
                owner_content=envelope.owner_content,
                owner_seat_id=envelope.owner_seat_id,
            ),
            "session-safety-veil",
        )
    return envelope, None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _run_state_safety(context) -> dict | None:
    run_state = getattr(context, "run_state", None)
    if isinstance(run_state, dict):
        safety = run_state.get("safety")
        if isinstance(safety, dict):
            return safety
    return None


def _context_session_safety(context) -> dict | None:
    session = getattr(context, "session", None)
    safety = session.get("safety") if isinstance(session, dict) else None
    return safety if isinstance(safety, dict) else None


def _extend_public_safety_terms(
    safety: dict,
    lines: list[str],
    veils: list[str],
    patterns: list[dict],
) -> bool:
    public_lines = _gateable_strings(safety.get("lines"))
    public_veils = _gateable_strings(safety.get("veils"))
    public_patterns = _gateable_patterns(safety.get("patterns"))
    lines.extend(public_lines)
    veils.extend(public_veils)
    patterns.extend(public_patterns)
    return bool(public_lines or public_veils or public_patterns)


def _extend_legacy_safety_terms(
    safety: dict,
    lines: list[str],
    veils: list[str],
    patterns: list[dict],
) -> None:
    _extend_public_safety_terms(safety, lines, veils, patterns)
    _extend_per_player_safety_terms(safety, lines, veils, patterns)


def _extend_per_player_safety_terms(
    safety: dict,
    lines: list[str],
    veils: list[str],
    patterns: list[dict],
) -> None:
    per_player = safety.get("perPlayer")
    if isinstance(per_player, list):
        for entry in per_player:
            if not isinstance(entry, dict):
                continue
            lines.extend(_string_list(entry.get("lines")))
            veils.extend(_string_list(entry.get("veils")))
            patterns.extend(_pattern_list(entry.get("patterns")))


def _compile_terms(values: list[str]) -> list[CompiledSafetyTerm]:
    return [
        compiled
        for compiled in (compile_safety_term(value) for value in values)
        if compiled.literals
    ]


def _gateable_strings(value) -> list[str]:
    return [
        item
        for item in _string_list(value)
        if compile_safety_term(item).literals
    ]


def _gateable_patterns(value) -> list[dict]:
    return [
        item
        for item in _pattern_list(value)
        if _is_gateable_pattern(item)
    ]


def _is_gateable_pattern(pattern: dict) -> bool:
    if pattern.get("target") not in {"line", "lines", "veil", "veils"}:
        return False
    return bool(compile_safety_term(pattern).literals)


def _pattern_list(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
