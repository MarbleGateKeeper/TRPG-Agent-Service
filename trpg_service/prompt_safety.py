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
