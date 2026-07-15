from trpg_service.domain import card_sheet as card_sheet_domain
from trpg_service.tables.service import TableError

MAX_CARD_SHEET_BYTES = card_sheet_domain.MAX_CARD_SHEET_BYTES


def validate_card_sheet_size(sheet: dict) -> None:
    try:
        card_sheet_domain.validate_card_sheet_size(sheet)
    except ValueError as exc:
        if str(exc) != "card_sheet_too_large":
            raise
        raise TableError("card_sheet_too_large") from exc
