import json

from trpg_service.tables.service import TableError

MAX_CARD_SHEET_BYTES = 64 * 1024


def validate_card_sheet_size(sheet: dict) -> None:
    serialized = json.dumps(
        sheet,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(serialized) > MAX_CARD_SHEET_BYTES:
        raise TableError("card_sheet_too_large")
