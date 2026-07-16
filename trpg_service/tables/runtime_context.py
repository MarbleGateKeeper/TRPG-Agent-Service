from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from trpg_service.runners.context_safety import pc_id_to_seat_key_from_context
from trpg_service.runners.package_cache import PackageReaderCache
from trpg_service.runners.runtime_context import (
    BudgetedRuntimeContext,
    ResolvedRuntimeContext,
    RuntimeContextRequest,
    RuntimeContextResolver,
    RunTurnContextResolver,
    _enforce_context_budget,
)
from trpg_service.runners.tokenizer import Tokenizer
from trpg_service.storage.content_entries import BoundContentEntry, ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    AccountRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    PlayTableRecord,
    PlayTableRunRecord,
    PlayTableSeatRecord,
    ScenarioVersionRecord,
    SeatBindingRecord,
)

_PUBLIC_AUDIENCES = frozenset({"public", "group"})
_GM_AUDIENCES = frozenset({"gm"})


@dataclass(frozen=True)
class _TableContextData:
    play_table_id: str
    scenario_version_id: str
    version_refs: tuple[str, ...]
    party: tuple[dict, ...]
    safety_items: tuple[str, ...]
    public_entries: tuple[dict, ...]
    gm_entries: tuple[dict, ...]
    private_entries: dict[str, tuple[dict, ...]]
    rule_stack: tuple[str, ...]
    background_stack: tuple[str, ...]


class TableBoundRuntimeContextResolver:
    def __init__(
        self,
        engine: Engine,
        *,
        merged_safety_view: Callable[[str, str], list[str]],
        fallback_resolver: RunTurnContextResolver | None = None,
        tokenizer: Tokenizer | None = None,
    ):
        self.engine = engine
        self.merged_safety_view = merged_safety_view
        self.fallback_resolver = fallback_resolver or RuntimeContextResolver(
            tokenizer=tokenizer
        )
        self.content_entries = ContentEntryStore(engine)

    def resolve(
        self,
        *,
        request: RuntimeContextRequest,
        prepared_package_paths: Sequence[str | Path],
        current_run_state: dict | None,
        messages: Sequence[dict],
        tool_results: Sequence[dict] = (),
        package_reader_cache: PackageReaderCache | None = None,
    ) -> ResolvedRuntimeContext:
        base = self.fallback_resolver.resolve(
            request=request,
            prepared_package_paths=prepared_package_paths,
            current_run_state=current_run_state,
            messages=messages,
            tool_results=tool_results,
            package_reader_cache=package_reader_cache,
        )
        table_data = self._load_table_data(request.run_id, request.current_seat_ids)
        if table_data is None:
            return base
        context = self._merge_table_context(base.context, table_data, request)
        return ResolvedRuntimeContext(
            context=context,
            uses_artifact_package_v1=base.uses_artifact_package_v1,
            pc_id_to_seat_key=pc_id_to_seat_key_from_context(context),
            safety_lines=tuple(table_data.safety_items),
            safety_veils=base.safety_veils,
            safety_patterns=base.safety_patterns,
        )

    def _load_table_data(
        self,
        run_id: str,
        current_seat_ids: Sequence[str],
    ) -> _TableContextData | None:
        with session_scope(self.engine) as session:
            link = session.scalar(
                select(PlayTableRunRecord).where(PlayTableRunRecord.run_id == run_id)
            )
            if link is None:
                return None
            table = session.get(PlayTableRecord, link.play_table_id)
            if table is None:
                return None
            version = session.get(ScenarioVersionRecord, table.scenario_version_id)
            if version is None:
                return None
            party = self._snapshot_party(session, link, table)
            host_account_id = table.host_account_id
            table_id = table.id
            scenario_version_id = table.scenario_version_id
            rule_stack = tuple(version.rule_stack)
            background_stack = tuple(version.background_stack)
        safety_items = tuple(self.merged_safety_view(host_account_id, table_id))
        version_refs = (scenario_version_id, *rule_stack, *background_stack)
        public_entries, gm_entries, private_entries = self._partition_entries(
            version_refs,
            current_seat_ids,
        )
        return _TableContextData(
            play_table_id=table_id,
            scenario_version_id=scenario_version_id,
            version_refs=version_refs,
            party=party,
            safety_items=safety_items,
            public_entries=public_entries,
            gm_entries=gm_entries,
            private_entries=private_entries,
            rule_stack=rule_stack,
            background_stack=background_stack,
        )

    def _snapshot_party(
        self,
        session,
        link: PlayTableRunRecord,
        table: PlayTableRecord,
    ) -> tuple[dict, ...]:
        bindings = list(
            session.scalars(
                select(SeatBindingRecord)
                .where(
                    SeatBindingRecord.platform == "napcat",
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                )
                .order_by(SeatBindingRecord.created_at, SeatBindingRecord.id)
            )
        )
        seat_key_by_user = {binding.user_id: binding.seat_key for binding in bindings}
        seats = list(
            session.scalars(
                select(PlayTableSeatRecord)
                .where(
                    PlayTableSeatRecord.table_id == table.id,
                    PlayTableSeatRecord.invite_status == "accepted",
                )
                .order_by(PlayTableSeatRecord.created_at, PlayTableSeatRecord.id)
            )
        )
        snapshots = {
            snapshot.card_id: snapshot
            for snapshot in session.scalars(
                select(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table.id)
            )
        }
        party: list[dict] = []
        for seat in seats:
            account = session.get(AccountRecord, seat.player_account_id)
            card = session.get(CharacterCardRecord, seat.card_id)
            snapshot = snapshots.get(seat.card_id)
            if account is None or card is None or snapshot is None:
                continue
            seat_key = seat_key_by_user.get(account.qq_user_id)
            if seat_key is None:
                continue
            party.append(
                {
                    "name": card.name,
                    "pcId": card.id,
                    "seatId": seat_key,
                    "sheet": deepcopy(snapshot.sheet),
                }
            )
        return tuple(party)

    def _partition_entries(
        self,
        version_refs: Sequence[str],
        current_seat_ids: Sequence[str],
    ) -> tuple[tuple[dict, ...], tuple[dict, ...], dict[str, tuple[dict, ...]]]:
        public_entries: list[dict] = []
        gm_entries: list[dict] = []
        private_entries: dict[str, list[dict]] = {
            seat_id: [] for seat_id in current_seat_ids
        }
        for version_ref in version_refs:
            for item in self.content_entries.entries_for_version(version_ref):
                payload = _content_entry_payload(version_ref, item)
                audiences = set(item.binding.audience)
                if audiences.intersection(_PUBLIC_AUDIENCES):
                    public_entries.append(payload)
                if audiences.intersection(_GM_AUDIENCES):
                    gm_entries.append(payload)
                for seat_id in current_seat_ids:
                    if f"seat:{seat_id}" in audiences:
                        private_entries[seat_id].append(payload)
        return (
            tuple(public_entries),
            tuple(gm_entries),
            {
                seat_id: tuple(entries)
                for seat_id, entries in private_entries.items()
                if entries
            },
        )

    def _merge_table_context(
        self,
        base: BudgetedRuntimeContext,
        table_data: _TableContextData,
        request: RuntimeContextRequest,
    ) -> BudgetedRuntimeContext:
        inline_members = dict(base.inline_members)
        inline_members["playTable.public"] = {
            "audience": "public",
            "entries": list(table_data.public_entries),
        }
        inline_members["playTable.gm"] = {
            "audience": "gm",
            "entries": list(table_data.gm_entries),
        }
        private_seat_context = deepcopy(base.private_seat_context or {})
        for seat_id, entries in table_data.private_entries.items():
            seat_context = dict(private_seat_context.get(seat_id) or {})
            seat_context["pinnedEntries"] = list(entries)
            private_seat_context[seat_id] = seat_context
        table_state = deepcopy(base.table_state)
        table_state.update(
            {
                "party": list(table_data.party),
                "safety": {"items": list(table_data.safety_items)},
            }
        )
        rule_context = deepcopy(base.rule_context)
        rule_context["pinnedStack"] = {
            "scenarioVersionId": table_data.scenario_version_id,
            "ruleVersionIds": list(table_data.rule_stack),
            "backgroundVersionIds": list(table_data.background_stack),
        }
        selected_member_ids = tuple(
            dict.fromkeys(
                (
                    *base.diagnostics.selected_member_ids,
                    "playTable.public",
                    "playTable.gm",
                    "tableState.party",
                    "tableState.safety",
                )
            )
        )
        diagnostics = replace(
            base.diagnostics,
            budget=request.budget,
            token_estimate=0,
            selected_member_ids=selected_member_ids,
        )
        context = replace(
            base,
            source_artifacts=(
                *base.source_artifacts,
                {
                    "type": "row-native-play-table",
                    "playTableId": table_data.play_table_id,
                    "versionRefs": list(table_data.version_refs),
                },
            ),
            table_state=table_state,
            private_seat_context=private_seat_context or None,
            rule_context=rule_context,
            inline_members=inline_members,
            diagnostics=diagnostics,
        )
        return _enforce_context_budget(context, request.budget)


def _content_entry_payload(version_ref: str, item: BoundContentEntry) -> dict[str, Any]:
    if item.entry.payload_kind == "text":
        value: Any = item.entry.payload_text
    elif item.entry.payload_kind == "blob":
        value = "[binary-content-omitted]"
    else:
        value = item.entry.payload_json
    return {
        "versionRef": version_ref,
        "document": item.binding.document,
        "documentKey": item.binding.document_key,
        "documentRole": item.binding.document_role,
        "value": deepcopy(value),
    }
