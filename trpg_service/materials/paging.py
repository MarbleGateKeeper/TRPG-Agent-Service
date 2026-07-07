TEXT_PAGE_DEFAULT = 6000
TEXT_PAGE_MAX = 12000


def non_negative_int(value, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def positive_int(value, default: int = TEXT_PAGE_DEFAULT, maximum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    parsed = max(1, parsed)
    if maximum is not None:
        return min(parsed, maximum)
    return parsed


def paged_text(text: str, offset=None, limit=None) -> dict:
    page_offset = non_negative_int(offset, default=0)
    page_limit = positive_int(limit, default=TEXT_PAGE_DEFAULT, maximum=TEXT_PAGE_MAX)
    chunk = text[page_offset : page_offset + page_limit]
    return {
        "text": chunk,
        "offset": page_offset,
        "totalChars": len(text),
        "truncated": page_offset + len(chunk) < len(text),
    }
