import re
import unicodedata
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CompiledSafetyTerm:
    literals: tuple[str, ...]
    boundary_literals: tuple[str, ...] = ()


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
        literals.extend(_pattern_literals_from_value(term.get("pattern")))
        literals.extend(_pattern_literals_from_value(term.get("patterns")))
        literals.extend(_pattern_literals_from_value(term.get("regex")))
        literals.extend(_pattern_literals_from_value(term.get("regexes")))

    return _compile_literals(literals)


def term_matches(normalized_text: str, term: CompiledSafetyTerm) -> bool:
    if not isinstance(normalized_text, str):
        normalized_text = ""
    compact_text = str(normalized_text)
    boundary_text = getattr(normalized_text, "boundary_text", compact_text)
    boundary_literals = term.boundary_literals or term.literals
    for literal, boundary_literal in zip(term.literals, boundary_literals, strict=False):
        if not literal:
            continue
        if _requires_latin_word_boundary(boundary_literal):
            pattern = rf"(?<![a-z0-9]){re.escape(boundary_literal)}(?![a-z0-9])"
            if re.search(pattern, boundary_text):
                return True
            continue
        if _is_single_cjk_literal(literal):
            if compact_text == literal or boundary_text == boundary_literal:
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


def _pattern_literals_from_value(value: Any) -> list[str]:
    if isinstance(value, str):
        return _pattern_literals(value)
    if isinstance(value, list):
        literals: list[str] = []
        for item in value:
            if isinstance(item, str):
                literals.extend(_pattern_literals(item))
        return literals
    return []


def _pattern_literals(pattern: str) -> list[str]:
    return [
        alternative.strip()
        for alternative in pattern.split("|")
        if alternative.strip()
    ]


def _compile_literals(values: list[str]) -> CompiledSafetyTerm:
    compact_literals: list[str] = []
    boundary_literals: list[str] = []
    seen: set[str] = set()
    for value in values:
        compact, boundary = _normalized_literal_pair(value)
        if not compact or compact in seen:
            continue
        seen.add(compact)
        compact_literals.append(compact)
        boundary_literals.append(boundary)
    return CompiledSafetyTerm(
        literals=tuple(compact_literals),
        boundary_literals=tuple(boundary_literals),
    )


def _requires_latin_word_boundary(literal: str) -> bool:
    return re.fullmatch(r"[a-z0-9]+(?: [a-z0-9]+)*", literal) is not None


def _is_single_cjk_literal(literal: str) -> bool:
    return len(literal) == 1 and "\u4e00" <= literal <= "\u9fff"


def _normalized_literal_pair(text: str) -> tuple[str, str]:
    if not isinstance(text, str):
        return "", ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    compact = "".join(character for character in folded if not character.isspace())
    return compact, _collapse_whitespace(folded)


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
