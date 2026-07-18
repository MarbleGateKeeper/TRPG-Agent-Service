from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Protocol

from sqlalchemy.orm import Session

from trpg_service.storage.cards import CardNodeStore, CharacterCardStore, settle_seat_in_session
from trpg_service.storage.models import (
    CardNodeRecord,
    CharacterCardRecord,
    ContentPackageVersionRecord,
    PlayTableSeatRecord,
)
from trpg_service.tables.card_sheet import validate_card_sheet_size
from trpg_service.tables.service import TableError, TableService


class CardMechanicsValidatorProtocol(Protocol):
    def validate(
        self,
        session: Session,
        sheet: dict,
        rule_stack: list[str],
        *,
        table_id: str,
        seat_id: str | None,
        now: datetime,
    ) -> None: ...


class CardFitnessCheckerProtocol(Protocol):
    def has_fitness_override(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
    ) -> bool: ...

    def evaluate_fitness(
        self,
        seat: PlayTableSeatRecord,
        *,
        scenario_version_id: str,
    ) -> object: ...

    def apply_fitness(
        self,
        session: Session,
        seat: PlayTableSeatRecord,
        *,
        evaluation: object | None,
        now: datetime,
    ) -> None: ...


@dataclass(frozen=True)
class UsableCardNode:
    card: CharacterCardRecord
    node: CardNodeRecord
    needs_adaptation: bool


@dataclass(frozen=True)
class CardService:
    cards: CharacterCardStore
    table_service: TableService
    validator: CardMechanicsValidatorProtocol | None = None
    nodes: CardNodeStore | None = None
    fitness_checker: CardFitnessCheckerProtocol | None = None

    def __post_init__(self) -> None:
        if self.nodes is None:
            object.__setattr__(self, "nodes", CardNodeStore(self.cards.engine))

    def create_card(
        self,
        player_account_id: str,
        *,
        series_id: str | None,
        name: str,
        sheet: dict,
        rule_version_ref: str | None,
        now: datetime,
        source_scenario_version_id: str | None = None,
    ) -> CharacterCardRecord:
        normalized_name = self._validate_card_values(
            player_account_id,
            series_id=series_id,
            name=name,
            sheet=sheet,
            rule_version_ref=rule_version_ref,
        )
        return self.cards.create(
            owner_account_id=player_account_id,
            series_id=series_id,
            name=normalized_name,
            sheet=sheet,
            rule_version_ref=rule_version_ref,
            forked_from=None,
            now=now,
            source_scenario_version_id=source_scenario_version_id,
        )

    def fork_card(
        self,
        player_account_id: str,
        source_card_id: str,
        *,
        series_id: str | None,
        rule_version_ref: str | None,
        name: str,
        sheet: dict,
        now: datetime,
        source_scenario_version_id: str | None = None,
    ) -> CharacterCardRecord:
        source = self.cards.get(source_card_id)
        if source is None or source.owner_account_id != player_account_id:
            raise TableError("card_not_usable")
        normalized_name = self._validate_card_values(
            player_account_id,
            series_id=series_id,
            name=name,
            sheet=sheet,
            rule_version_ref=rule_version_ref,
        )
        return self.cards.create(
            owner_account_id=player_account_id,
            series_id=series_id,
            name=normalized_name,
            sheet=sheet,
            rule_version_ref=rule_version_ref,
            forked_from=source.id,
            now=now,
            source_scenario_version_id=source_scenario_version_id,
        )

    def usable_nodes(
        self,
        player_account_id: str,
        table_id: str,
    ) -> list[UsableCardNode]:
        table = self.table_service.tables.get(table_id)
        if table is None:
            raise TableError("not_found")
        scenario = self.table_service.scenario_for_table(table)
        version = self.table_service.scenario_version_for_table(table)
        cards = [
            card
            for card in self.cards.list_for_owner_series(
                player_account_id,
                scenario.series_id,
            )
            if not card.retired
        ]
        nodes_by_card = self.node_store.trees_for_cards([card.id for card in cards])
        version_ids = list(version.rule_stack)
        version_ids.extend(
            node.rule_version_ref
            for nodes in nodes_by_card.values()
            for node in nodes
            if node.rule_version_ref is not None
        )
        versions_by_id = self.table_service.library.content_packages.versions_by_id(
            version_ids
        )
        usable = []
        for card in cards:
            for node in nodes_by_card[card.id]:
                compatible, needs_adaptation = self._node_rule_compatibility(
                    node,
                    version.rule_stack,
                    versions_by_id=versions_by_id,
                )
                if compatible:
                    usable.append(
                        UsableCardNode(
                            card=card,
                            node=node,
                            needs_adaptation=needs_adaptation,
                        )
                    )
        return usable

    def usable_cards(
        self,
        player_account_id: str,
        table_id: str,
    ) -> list[CharacterCardRecord]:
        table = self.table_service.tables.get(table_id)
        if table is None:
            raise TableError("not_found")
        scenario = self.table_service.scenario_for_table(table)
        version = self.table_service.scenario_version_for_table(table)
        return [
            card
            for card in self.cards.list_for_owner_series(
                player_account_id,
                scenario.series_id,
            )
            if not card.retired and self._rule_matches(card, version.rule_stack)
        ]

    def enter_with_node(
        self,
        player_account_id: str,
        table_id: str,
        node_id: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table, seat = self._accepted_seat(player_account_id, table_id)
        node = self.node_store.get(node_id)
        card = self.cards.get(node.card_id) if node is not None else None
        if card is None or card.owner_account_id != player_account_id or card.retired:
            raise TableError("card_not_usable")
        scenario = self.table_service.scenario_for_table(table)
        if card.series_id != scenario.series_id:
            raise TableError("card_not_usable")
        version = self.table_service.scenario_version_for_table(table)
        compatible, _ = self._node_rule_compatibility(node, version.rule_stack)
        if not compatible:
            raise TableError("card_not_usable")
        try:
            return self.node_store.enter_working_copy(
                seat_id=seat.id,
                table_id=table.id,
                player_account_id=player_account_id,
                node_id=node.id,
                now=now,
            )
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def update_working_copy(
        self,
        player_account_id: str,
        table_id: str,
        sheet: dict,
        *,
        expected_revision: int | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table, seat = self._accepted_seat(player_account_id, table_id)
        if not isinstance(sheet, dict):
            raise TableError("invalid_card_sheet")
        validate_card_sheet_size(sheet)
        if seat.source_node_id is None or seat.working_sheet is None:
            raise TableError("seat_working_copy_not_set")
        try:
            return self.node_store.update_seat_working_copy(
                seat_id=seat.id,
                table_id=table.id,
                player_account_id=player_account_id,
                sheet=sheet,
                rule_version_ref=seat.working_rule_version_ref,
                expected_card_id=seat.card_id,
                expected_source_node_id=seat.source_node_id,
                expected_working_rule_version_ref=seat.working_rule_version_ref,
                expected_working_revision=(
                    seat.working_revision if expected_revision is None else expected_revision
                ),
                now=now,
            )
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def migration_chain(
        self,
        player_account_id: str,
        table_id: str,
        card_id: str,
        target_version_id: str,
    ) -> dict[str, object]:
        _, seat, _, current, target = self._adaptation_context(
            player_account_id,
            table_id,
            target_version_id,
        )
        if seat.card_id != card_id:
            raise TableError("card_not_usable")
        if current.package_id != target.package_id:
            return {"crossPackage": True, "steps": []}
        steps = [
            {
                "version": version.version,
                "migrationNotes": version.migration_notes,
            }
            for version in self.table_service.library.content_packages.versions_for(
                target.package_id
            )
            if current.version < version.version <= target.version
        ]
        return {"crossPackage": False, "steps": steps}

    def _crosses_preserved_major(self, current, target) -> bool:
        # 大升级"保留旧线"的边界必须对跳版适配同样生效:
        # (current, target] 区间内任一版本带 major+preserve 即产平行分叉,
        # 否则 v1→v3 跳过 v2 的保留边界会静默丢掉旧版本线(验收 m6)。
        if current.package_id != target.package_id or target.id == current.id:
            return False
        low, high = sorted((current.version, target.version))
        return any(
            version.major_upgrade
            and version.preserve_previous
            and low < version.version <= high
            for version in self.table_service.library.content_packages.versions_for(
                current.package_id
            )
        )

    def adapt_working_copy(
        self,
        player_account_id: str,
        table_id: str,
        sheet: dict,
        target_version_id: str,
        *,
        now: datetime,
        expected_card_id: str | None = None,
        expected_revision: int | None = None,
    ) -> PlayTableSeatRecord:
        table, seat, _, current, target = self._adaptation_context(
            player_account_id,
            table_id,
            target_version_id,
            expected_card_id=expected_card_id,
        )
        if not isinstance(sheet, dict):
            raise TableError("invalid_card_sheet")
        validate_card_sheet_size(sheet)
        if current.package_id != target.package_id:
            raise TableError("card_adaptation_package_mismatch")
        try:
            return self.node_store.adapt_seat_working_copy(
                seat_id=seat.id,
                table_id=table.id,
                player_account_id=player_account_id,
                sheet=sheet,
                target_version_ref=target.id,
                create_major_fork=self._crosses_preserved_major(current, target),
                expected_card_id=seat.card_id,
                expected_source_node_id=seat.source_node_id,
                expected_working_rule_version_ref=seat.working_rule_version_ref,
                expected_working_revision=(
                    seat.working_revision if expected_revision is None else expected_revision
                ),
                validate=self.validator.validate if self.validator is not None else None,
                now=now,
            )
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def upgrade_card(
        self,
        player_account_id: str,
        table_id: str,
        card_id: str,
        sheet: dict,
        target_version_id: str,
        *,
        expected_revision: int | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        _, seat = self._accepted_seat(player_account_id, table_id)
        if seat.card_id != card_id:
            raise TableError("card_not_usable")
        return self.adapt_working_copy(
            player_account_id,
            table_id,
            sheet,
            target_version_id,
            now=now,
            expected_card_id=card_id,
            expected_revision=expected_revision,
        )

    def settle_card_node(
        self,
        seat: PlayTableSeatRecord,
        kind: str,
        experience: list,
        growth_proposal: dict | None = None,
        chapter_text: str | None = None,
        *,
        now: datetime,
    ) -> CardNodeRecord:
        try:
            return self.node_store.settle_seat(
                seat_id=seat.id,
                kind=kind,
                experience=experience,
                growth_proposal=growth_proposal,
                chapter_text=chapter_text,
                now=now,
            )
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def settle_card_node_in_session(
        self,
        session,
        seat_id: str,
        kind: str,
        experience: list,
        growth_proposal: dict | None = None,
        chapter_text: str | None = None,
        *,
        now: datetime,
    ) -> CardNodeRecord:
        try:
            return settle_seat_in_session(
                session,
                seat_id=seat_id,
                kind=kind,
                experience=experience,
                growth_proposal=growth_proposal,
                chapter_text=chapter_text,
                now=now,
            )
        except ValueError as exc:
            raise TableError(str(exc)) from exc

    def assign_card(
        self,
        player_account_id: str,
        table_id: str,
        card_id: str,
        *,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table, _ = self._accepted_seat(player_account_id, table_id)
        card = self.cards.get(card_id)
        if card is None or card.owner_account_id != player_account_id or card.retired:
            raise TableError("card_not_usable")
        scenario = self.table_service.scenario_for_table(table)
        if card.series_id != scenario.series_id:
            raise TableError("card_not_usable")
        version = self.table_service.scenario_version_for_table(table)
        if not self._rule_matches(card, version.rule_stack):
            raise TableError("card_version_mismatch")
        root = next(
            (node for node in self.node_store.tree_for_card(card.id) if node.parent_id is None),
            None,
        )
        if root is None:
            raise TableError("card_not_usable")
        return self.enter_with_node(
            player_account_id,
            table_id,
            root.id,
            now=now,
        )

    def set_ready(
        self,
        player_account_id: str,
        table_id: str,
        ready: bool,
        *,
        expected_context: PlayTableSeatRecord | None = None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        table, seat = self._accepted_seat(player_account_id, table_id)
        if ready and (
            seat.card_id is None or seat.source_node_id is None or seat.working_sheet is None
        ):
            raise TableError("card_required")
        try:
            if ready and self.fitness_checker is not None:
                context = self.node_store.prepare_seat_ready(
                    seat_id=seat.id,
                    table_id=table.id,
                    player_account_id=player_account_id,
                    expected_context=expected_context,
                    validate=(
                        self.validator.validate if self.validator is not None else None
                    ),
                    has_fitness_override=self.fitness_checker.has_fitness_override,
                    now=now,
                )
                evaluation = (
                    None
                    if context.fitness_overridden
                    else self.fitness_checker.evaluate_fitness(
                        context.seat,
                        scenario_version_id=context.scenario_version_id,
                    )
                )
                updated = self.node_store.finalize_seat_ready(
                    context,
                    apply_fitness=partial(
                        self.fitness_checker.apply_fitness,
                        evaluation=evaluation,
                    ),
                    now=now,
                )
            else:
                updated = self.node_store.set_seat_ready(
                    seat_id=seat.id,
                    table_id=table.id,
                    player_account_id=player_account_id,
                    ready=ready,
                    expected_context=expected_context,
                    validate=(
                        self.validator.validate
                        if ready and self.validator is not None
                        else None
                    ),
                    now=now,
                )
        except TableError:
            raise
        except ValueError as exc:
            raise TableError(str(exc)) from exc
        return updated

    def accept_reopen(
        self,
        player_account_id: str,
        table_id: str,
        *,
        choice: str,
        node_id: str | None,
        now: datetime,
    ) -> PlayTableSeatRecord:
        source = self.table_service.tables.source_for_reopen(table_id)
        seat = self.table_service.seats.get_by_player(table_id, player_account_id)
        if source is None or seat is None:
            raise TableError("not_found")
        if choice not in {"snapshot", "current"}:
            raise TableError("invalid_reopen_card_choice")
        if choice == "current" and node_id is None:
            raise TableError("reopen_current_node_required")
        if choice == "snapshot" and node_id is not None:
            raise TableError("reopen_snapshot_node_forbidden")

        if choice == "snapshot":
            if self.table_service.snapshots is None:
                raise RuntimeError("table_card_stores_not_configured")
            source_seat = self.table_service.seats.get_by_player(
                source.id,
                player_account_id,
            )
            if (
                source_seat is None
                or source_seat.card_id is None
                or source_seat.source_node_id is None
            ):
                raise TableError("reopen_snapshot_not_found")
            snapshot = self.table_service.snapshots.get_for_card_table(
                source_seat.card_id,
                source.id,
            )
            if snapshot is None or not isinstance(snapshot.sheet, dict):
                raise TableError("reopen_snapshot_not_found")
            validate_card_sheet_size(snapshot.sheet)
            if (
                seat.invite_status == "accepted"
                and seat.ready
                and seat.card_id == source_seat.card_id
                and seat.source_node_id == source_seat.source_node_id
                and seat.working_sheet == snapshot.sheet
                and seat.working_rule_version_ref
                == source_seat.working_rule_version_ref
            ):
                return seat
            self.table_service.respond(
                player_account_id,
                table_id,
                accept=True,
                with_reopen_choice=True,
                now=now,
            )
            self.enter_with_node(
                player_account_id,
                table_id,
                source_seat.source_node_id,
                now=now,
            )
            try:
                chosen = self.table_service.seats.set_working_copy(
                    seat.id,
                    source_node_id=source_seat.source_node_id,
                    sheet=snapshot.sheet,
                    rule_version_ref=source_seat.working_rule_version_ref,
                    now=now,
                )
            except ValueError as exc:
                raise TableError(str(exc)) from exc
        else:
            if node_id is not None and self.node_store.children_of(node_id):
                raise TableError("reopen_current_node_not_leaf")
            if seat.invite_status == "accepted" and seat.ready and seat.source_node_id == node_id:
                return seat
            self.table_service.respond(
                player_account_id,
                table_id,
                accept=True,
                with_reopen_choice=True,
                now=now,
            )
            chosen = self.enter_with_node(
                player_account_id,
                table_id,
                node_id,
                now=now,
            )
        return self.set_ready(
            player_account_id,
            table_id,
            True,
            expected_context=chosen,
            now=now,
        )

    def _validate_card_values(
        self,
        player_account_id: str,
        *,
        series_id: str | None,
        name: str,
        sheet: dict,
        rule_version_ref: str | None,
    ) -> str:
        account = self.table_service.accounts.get_by_id(player_account_id)
        if account is None or account.status != "active":
            raise TableError("account_not_active")
        normalized_name = name.strip()
        if not normalized_name:
            raise TableError("invalid_card_name")
        if not isinstance(sheet, dict):
            raise TableError("invalid_card_sheet")
        validate_card_sheet_size(sheet)
        if series_id is not None and self.table_service.library.series.get(series_id) is None:
            raise TableError("series_not_found")
        if rule_version_ref is not None:
            version = self.table_service.library.content_packages.get_version(rule_version_ref)
            package = (
                self.table_service.library.content_packages.get(version.package_id)
                if version is not None
                else None
            )
            if package is None or package.kind != "rule":
                raise TableError("invalid_rule_version")
        return normalized_name

    def _accepted_seat(
        self,
        player_account_id: str,
        table_id: str,
    ):
        table = self.table_service.tables.get(table_id)
        seat = self.table_service.seats.get_by_player(table_id, player_account_id)
        if table is None or seat is None:
            raise TableError("not_found")
        if table.status not in {"preparing", "ready"}:
            raise TableError("table_not_preparing")
        if seat.invite_status != "accepted":
            raise TableError("invite_not_accepted")
        return table, seat

    def _adaptation_context(
        self,
        player_account_id: str,
        table_id: str,
        target_version_id: str,
        *,
        expected_card_id: str | None = None,
    ):
        table, seat = self._accepted_seat(player_account_id, table_id)
        if expected_card_id is not None and seat.card_id != expected_card_id:
            raise TableError("card_not_usable")
        card = self.cards.get(seat.card_id or "")
        if (
            card is None
            or card.owner_account_id != player_account_id
            or card.retired
            or seat.source_node_id is None
            or seat.working_sheet is None
            or seat.working_rule_version_ref is None
        ):
            raise TableError("card_not_usable")
        scenario = self.table_service.scenario_for_table(table)
        if card.series_id != scenario.series_id:
            raise TableError("card_not_usable")
        scenario_version = self.table_service.scenario_version_for_table(table)
        target = self.table_service.library.content_packages.get_version(target_version_id)
        if target_version_id not in scenario_version.rule_stack or target is None:
            raise TableError("card_upgrade_target_invalid")
        current = self.table_service.library.content_packages.get_version(
            seat.working_rule_version_ref
        )
        if current is None:
            raise TableError("card_adaptation_package_mismatch")
        return table, seat, card, current, target

    def _node_rule_compatibility(
        self,
        node: CardNodeRecord,
        rule_stack: list[str],
        *,
        versions_by_id: dict[str, ContentPackageVersionRecord] | None = None,
    ) -> tuple[bool, bool]:
        if not rule_stack:
            return node.rule_version_ref is None, False
        if node.rule_version_ref is None:
            return False, False
        if versions_by_id is None:
            versions_by_id = self.table_service.library.content_packages.versions_by_id(
                [node.rule_version_ref, *rule_stack]
            )
        source = versions_by_id.get(node.rule_version_ref)
        if source is None:
            return False, False
        target_versions = [versions_by_id.get(version_id) for version_id in rule_stack]
        package_in_stack = any(
            target is not None and target.package_id == source.package_id
            for target in target_versions
        )
        return package_in_stack, package_in_stack and node.rule_version_ref not in rule_stack

    @property
    def node_store(self) -> CardNodeStore:
        assert self.nodes is not None
        return self.nodes

    @staticmethod
    def _rule_matches(card: CharacterCardRecord, rule_stack: list[str]) -> bool:
        if not rule_stack:
            return card.rule_version_ref is None
        return card.rule_version_ref in rule_stack
