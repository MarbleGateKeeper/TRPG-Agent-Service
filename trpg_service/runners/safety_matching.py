import re
import unicodedata
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CompiledSafetyTerm:
    literals: tuple[str, ...]


class _NormalizedSafetyText(str):
    def __new__(cls, compact: str, boundary_text: str):
        instance = super().__new__(cls, compact)
        instance.boundary_text = boundary_text
        return instance


def nfkc_normalize(text: str) -> str:
    if not isinstance(text, str):
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    compact = "".join(character for character in folded if not character.isspace())
    return _NormalizedSafetyText(compact, _collapse_whitespace(folded))


def normalize_stop_signal(text: str) -> str:
    return str(nfkc_normalize(text))


def compile_safety_term(term: Any) -> CompiledSafetyTerm:
    literals: list[str] = []
    if isinstance(term, str):
        literals.append(term)
    elif isinstance(term, dict):
        literals.extend(_aliases_from_value(term.get("alias")))
        literals.extend(_aliases_from_value(term.get("aliases")))

    return CompiledSafetyTerm(literals=_dedupe_normalized(literals))


def term_matches(normalized_text: str, term: CompiledSafetyTerm) -> bool:
    if not isinstance(normalized_text, str):
        normalized_text = ""
    compact_text = str(normalized_text)
    boundary_text = getattr(normalized_text, "boundary_text", compact_text)
    for literal in term.literals:
        if not literal:
            continue
        if _requires_latin_word_boundary(literal):
            pattern = rf"(?<![a-z0-9]){re.escape(literal)}(?![a-z0-9])"
            if re.search(pattern, boundary_text):
                return True
            continue
        if literal in compact_text:
            return True
    return False


def _aliases_from_value(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _dedupe_normalized(values: list[str]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            literal
            for literal in (str(nfkc_normalize(value)) for value in values)
            if literal
        )
    )


def _requires_latin_word_boundary(literal: str) -> bool:
    return len(literal) < 3 and re.fullmatch(r"[a-z0-9]+", literal) is not None


def _collapse_whitespace(text: str) -> str:
    parts: list[str] = []
    previous_was_space = False
    for character in text:
        if character.isspace():
            if not previous_was_space:
                parts.append(" ")
            previous_was_space = True
            continue
        parts.append(character)
        previous_was_space = False
    return "".join(parts).strip()
