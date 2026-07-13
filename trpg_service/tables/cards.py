from dataclasses import dataclass
from datetime import datetime

from trpg_service.storage.cards import CharacterCardStore
from trpg_service.storage.models import CharacterCardRecord
from trpg_service.tables.service import TableError, TableService


@dataclass(frozen=True)
class CardService:
    cards: CharacterCardStore
    table_service: TableService

    def create_card(
        self,
        player_account_id: str,
        *,
        series_id: str | None,
        name: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
    ) -> CharacterCardRecord:
        account = self.table_service.accounts.get_by_id(player_account_id)
        if account is None or account.status != "active":
            raise TableError("account_not_active")
        normalized_name = name.strip()
        if not normalized_name:
            raise TableError("invalid_card_name")
        if not isinstance(sheet, dict):
            raise TableError("invalid_card_sheet")
        if series_id is not None and self.table_service.library.series.get(series_id) is None:
            raise TableError("series_not_found")
        if rule_version_ref is not None:
            version = self.table_service.library.content_packages.get_version(
                rule_version_ref
            )
            package = (
                self.table_service.library.content_packages.get(version.package_id)
                if version is not None
                else None
            )
            if package is None or package.kind != "rule":
                raise TableError("invalid_rule_version")
        return self.cards.create(
            owner_account_id=player_account_id,
            series_id=series_id,
            name=normalized_name,
            sheet=sheet,
            rule_version_ref=rule_version_ref,
            forked_from=None,
            now=now,
        )

    def usable_cards(
        self,
        player_account_id: str,
        table_id: str,
    ) -> list[CharacterCardRecord]:
        table = self.table_service.tables.get(table_id)
        if table is None:
            raise TableError("not_found")
        scenario = self.table_service._scenario_for_table(table)
        version = self.table_service.scenario_version_for_table(table)
        return [
            card
            for card in self.cards.list_for_owner_series(
                player_account_id,
                scenario.series_id,
            )
            if not card.retired and self._rule_matches(card, version.rule_stack)
        ]

    def assign_card(
        self,
        player_account_id: str,
        table_id: str,
        card_id: str,
        *,
        now: datetime,
    ):
        table, seat = self._accepted_seat(player_account_id, table_id)
        card = self.cards.get(card_id)
        if card is None or card.owner_account_id != player_account_id or card.retired:
            raise TableError("card_not_usable")
        scenario = self.table_service._scenario_for_table(table)
        if card.series_id != scenario.series_id:
            raise TableError("card_not_usable")
        version = self.table_service.scenario_version_for_table(table)
        if not self._rule_matches(card, version.rule_stack):
            raise TableError("card_version_mismatch")
        assigned = self.table_service.seats.assign_card(seat.id, card.id, now=now)
        self.table_service.sync_readiness(table.id, now=now)
        return assigned

    def set_ready(
        self,
        player_account_id: str,
        table_id: str,
        ready: bool,
        *,
        now: datetime,
    ):
        table, seat = self._accepted_seat(player_account_id, table_id)
        if ready and seat.card_id is None:
            raise TableError("card_required")
        updated = self.table_service.seats.set_ready(seat.id, ready, now=now)
        self.table_service.sync_readiness(table.id, now=now)
        return updated

    def _accepted_seat(self, player_account_id: str, table_id: str):
        table = self.table_service.tables.get(table_id)
        seat = self.table_service.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None:
            raise TableError("not_found")
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        if seat.invite_status != "accepted":
            raise TableError("invite_not_accepted")
        return table, seat

    @staticmethod
    def _rule_matches(card: CharacterCardRecord, rule_stack: list[str]) -> bool:
        if not rule_stack:
            return card.rule_version_ref is None
        return card.rule_version_ref in rule_stack
