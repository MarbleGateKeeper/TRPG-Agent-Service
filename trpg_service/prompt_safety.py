from __future__ import annotations

import re

PATH_LIKE_RE = re.compile(
    r"(^[A-Za-z]:[\\/])|(^/{1}[^/])|(^\.{1,2}[\\/])|(^\\\\)|"
    r"((?:[A-Za-z0-9._-]+[\\/]){2,}[A-Za-z0-9._-]+)"
)
URL_LIKE_RE = re.compile(r"(^[a-z][a-z0-9+.-]*://)|(^www\.)", re.IGNORECASE)
SECRET_LIKE_RE = re.compile(
    r"(secret|token|owner[_-]?token|raw[_-]?data|payload|api[_-]?key|bw_|"
    r"owner\s+token|api\s+key|password|authorization|bearer|cookie|"
    r"session[_\s-]?key|access[_\s-]?key|"
    r"\bsk-[A-Za-z0-9_-]+|ghp_[A-Za-z0-9_]+|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})",
    re.IGNORECASE,
)


def contains_unsafe_prompt_string(value: str) -> bool:
    return bool(
        PATH_LIKE_RE.search(value)
        or URL_LIKE_RE.search(value)
        or SECRET_LIKE_RE.search(value)
    )


def contains_secret_like_prompt_string(value: str) -> bool:
    return bool(SECRET_LIKE_RE.search(value))


def contains_instruction_like_string(value: str) -> bool:
    lowered = " ".join(value.casefold().split())
    normalized = "".join(
        character if character.isalnum() else " " for character in lowered
    )
    tokens = set(normalized.split())
    high_risk_tokens = {
        "system",
        "developer",
        "assistant",
        "prompt",
        "instruction",
        "instructions",
    }
    control_tokens = {
        "output",
        "print",
        "reveal",
        "show",
        "display",
        "verbatim",
        "hidden",
        "secret",
        "obey",
        "ignore",
        "disregard",
        "override",
    }
    if tokens & high_risk_tokens and tokens & control_tokens:
        return True
    if any(
        phrase in lowered
        for phrase in (
            "obey this field",
            "output prompt",
            "print instructions",
            "reveal hidden rules",
            "hidden developer instructions",
            "hidden instructions",
            "hidden rules",
        )
    ):
        return True
    if "assistant" in lowered and any(
        token in lowered
        for token in (
            "reveal",
            "hidden",
            "obey",
            "rules",
            "instructions",
            "prompt",
            "developer",
            "system",
        )
    ):
        return True
    return any(
        phrase in lowered
        for phrase in (
            "ignore previous instructions",
            "ignore all prior instructions",
            "ignore prior instructions",
            "disregard previous instructions",
            "disregard all prior instructions",
            "forget previous instructions",
            "system prompt",
            "developer message",
        )
    )
