import asyncio
import base64
from copy import deepcopy
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.api.content_modes import scenario_content_mode
from trpg_service.api.platform_auth import platform_now, require_platform_account
from trpg_service.library.content import player_safe_content_entries
from trpg_service.library.visibility import viewer_context
from trpg_service.storage.models import (
    AccountRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    ScenarioVersionRecord,
)
from trpg_service.tables.card_assist import (
    CardAssistAdaptationContext,
    bounded_fitness_issues,
)
from trpg_service.tables.service import StartResult, TableError
from trpg_service.texts import (
    TABLE_BELOW_MINIMUM_CONTINUE_MESSAGE,
    table_invite_fallback_message,
    table_invite_private_message,
    table_settlement_announcement,
)

router = APIRouter(prefix="/platform/api/tables", tags=["platform-tables"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


class RespondRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    accept: bool
    card_choice: Literal["snapshot", "current"] | None = Field(
        default=None,
        alias="cardChoice",
    )
    node_id: str | None = Field(default=None, alias="nodeId", min_length=1)

    @model_validator(mode="after")
    def validate_reopen_choice(self):
        if self.card_choice is None:
            if self.node_id is not None:
                raise ValueError("nodeId requires cardChoice")
            return self
        if not self.accept:
            raise ValueError("cardChoice requires acceptance")
        if (self.card_choice == "current") != (self.node_id is not None):
            raise ValueError("current requires nodeId and snapshot forbids nodeId")
        return self


class CreateCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=200)
    sheet: dict
    rule_version_ref: str | None = Field(default=None, alias="ruleVersionRef")


class CastRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    option_id: str = Field(alias="optionId", min_length=1)


class AssignCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    card_id: str = Field(alias="cardId", min_length=1)


class ReadyRequest(BaseModel):
    ready: bool


class FitnessOverrideRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seat_id: str = Field(alias="seatId", min_length=1)
    expected_revision: int = Field(alias="expectedRevision", ge=0)


class NodeEntryRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    node_id: str = Field(alias="nodeId", min_length=1)


class WorkingCopyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sheet: dict
    expected_revision: int = Field(alias="expectedRevision", ge=0)


class AdaptRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sheet: dict
    target_version_id: str = Field(alias="targetVersionId", min_length=1)
    expected_revision: int = Field(alias="expectedRevision", ge=0)


class UpgradeCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    card_id: str = Field(alias="cardId", min_length=1)
    sheet: dict
    target_version_id: str = Field(alias="targetVersionId", min_length=1)
    expected_revision: int = Field(alias="expectedRevision", ge=0)


class SafetyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    text: str | None = None
    notes: str | None = None


class CardAssistRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    text: str | None = None
    message: str | None = None
    target_version_id: str | None = Field(default=None, alias="targetVersionId", min_length=1)
    expected_revision: int | None = Field(default=None, alias="expectedRevision", ge=0)

    @model_validator(mode="after")
    def validate_adaptation_target(self):
        if (self.target_version_id is None) != (self.expected_revision is None):
            raise ValueError("targetVersionId and expectedRevision must be provided together")
        return self


class ForkCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source_card_id: str = Field(alias="sourceCardId", min_length=1)
    series_id: str | None = Field(default=None, alias="seriesId")
    rule_version_ref: str | None = Field(default=None, alias="ruleVersionRef")
    name: str = Field(min_length=1, max_length=200)
    sheet: dict


class ConfigRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    deadline_at: datetime | None = Field(default=None, alias="deadlineAt")
    canon_node_id: str | None = Field(default=None, alias="canonNodeId")
    host_plays: bool | None = Field(default=None, alias="hostPlays")


class InviteRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    qq_user_id: str = Field(alias="qqUserId", min_length=1, max_length=64, pattern=r"^\d+$")


class OpenTableRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    group_id: str = Field(alias="groupId", min_length=1, max_length=64)
    share_code: str = Field(alias="shareCode", min_length=1, max_length=64)


class DecideRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    action: Literal["extend", "start_without_unready", "cancel"]
    deadline_at: datetime | None = Field(default=None, alias="deadlineAt")


class DepartureRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seat_id: str = Field(alias="seatId", min_length=1)


class DepartureConfirmRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    selection: int | None = Field(default=None, ge=1)
    custom_text: str | None = Field(default=None, alias="customText", min_length=1, max_length=800)

    @model_validator(mode="after")
    def validate_choice(self):
        if (self.selection is None) == (self.custom_text is None):
            raise ValueError("provide exactly one departure choice")
        return self


class SettlementConfirmRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    selection: int | None = Field(default=None, ge=1)
    custom_text: str | None = Field(
        default=None,
        alias="customText",
        min_length=1,
        max_length=800,
    )

    @model_validator(mode="after")
    def validate_choice(self):
        if (self.selection is None) == (self.custom_text is None):
            raise ValueError("provide exactly one settlement choice")
        return self


class AchievementAddRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seat_id: str = Field(alias="seatId", min_length=1)
    definition_id: str = Field(alias="definitionId", min_length=1)


def _raise_table_http_error(error: TableError) -> None:
    if error.reason == "not_found":
        raise HTTPException(status_code=404, detail="not_found") from error
    if error.reason == "card_unfit":
        raise HTTPException(
            status_code=400,
            detail={
                "reason": "card_unfit",
                "issues": bounded_fitness_issues(error.details.get("issues")),
            },
        ) from error
    if error.reason in {
        "departure_request_missing",
        "departure_request_pending",
        "decision_pending",
        "group_active_table_conflict",
        "settlement_decision_missing",
        "table_not_settleable",
        "table_not_terminal",
        "table_not_active",
        "table_not_ready",
        "table_not_suspended",
        "table_run_validation_failed",
    }:
        raise HTTPException(status_code=409, detail=error.reason) from error
    raise HTTPException(status_code=400, detail=error.reason) from error


def _scenario_version_payload(version: ScenarioVersionRecord) -> dict:
    return {
        "id": version.id,
        "version": version.version,
        "migrationNotes": version.migration_notes,
        "majorUpgrade": version.major_upgrade,
        "preservePrevious": version.preserve_previous,
    }


def _version_spectrum_payload(request: Request, version: ScenarioVersionRecord) -> dict:
    return {
        "scenarioVersion": _scenario_version_payload(version),
        "ruleStack": [
            _package_version_payload(request, version_id) for version_id in version.rule_stack
        ],
        "backgroundStack": [
            _package_version_payload(request, version_id) for version_id in version.background_stack
        ],
    }


def _table_payload(request: Request, table: PlayTableRecord) -> dict:
    scenario = request.app.state.table_service.scenario_for_table(table)
    version = request.app.state.table_service.scenario_version_for_table(table)
    version_spectrum = _version_spectrum_payload(request, version)
    scenario_version = version_spectrum["scenarioVersion"]
    rule_stack = version_spectrum["ruleStack"]
    background_stack = version_spectrum["backgroundStack"]
    return {
        "id": table.id,
        "groupId": table.group_id,
        "scenarioId": scenario.id,
        "scenarioName": scenario.name,
        "scenarioVersionId": table.scenario_version_id,
        "scenarioVersion": scenario_version,
        "ruleStack": version.rule_stack,
        "backgroundStack": version.background_stack,
        "ruleStackPackages": rule_stack,
        "backgroundStackPackages": background_stack,
        "versionSpectrum": version_spectrum,
        "canonNodeId": table.canon_node_id,
        "hostAccountId": table.host_account_id,
        "hostPlays": table.host_plays,
        "reopenedAs": table.reopened_as,
        "reopenedFrom": (
            source.id
            if (source := request.app.state.table_service.tables.source_for_reopen(table.id))
            is not None
            else None
        ),
        "status": table.status,
        "deadlineAt": table.deadline_at.isoformat(),
        "hardDeadlineAt": table.hard_deadline_at.isoformat(),
        "halfwayRemindedAt": _iso(table.halfway_reminded_at),
        "finalRemindedAt": _iso(table.final_reminded_at),
        "decisionRequestedAt": _iso(table.decision_requested_at),
        "suspensionSummary": table.suspension_summary,
    }


def _seat_payload(request: Request, seat: PlayTableSeatRecord, *, audits=None) -> dict:
    account = request.app.state.account_store.get_by_id(seat.player_account_id)
    card = (
        request.app.state.character_card_store.get(seat.card_id)
        if seat.card_id is not None
        else None
    )
    blocked_issues: list[str] = []
    fitness_blocked = False
    if seat.working_sheet is not None:
        if audits is None:
            audits = request.app.state.play_table_audit_store.list_for_table(seat.table_id)
        overridden = any(
            audit.seat_id == seat.id
            and audit.kind == "card_fitness_overridden"
            and audit.payload.get("workingRevision") == seat.working_revision
            for audit in audits
        )
        latest_block = next(
            (
                audit
                for audit in reversed(audits)
                if audit.seat_id == seat.id
                and audit.kind == "card_fitness_blocked"
                and audit.payload.get("workingRevision") == seat.working_revision
            ),
            None,
        )
        if latest_block is not None and not overridden:
            fitness_blocked = True
            blocked_issues = bounded_fitness_issues(latest_block.payload.get("issues"))
    return {
        "id": seat.id,
        "playerAccountId": seat.player_account_id,
        "qqUserId": account.qq_user_id if account is not None else None,
        "inviteStatus": seat.invite_status,
        "reachable": seat.reachable,
        "cardId": seat.card_id,
        "cardName": card.name if card is not None else None,
        "ready": seat.ready,
        "sourceNodeId": seat.source_node_id,
        "workingRuleVersionRef": seat.working_rule_version_ref,
        "workingRevision": seat.working_revision,
        "workingContextRevision": seat.working_context_revision,
        "fitnessBlocked": fitness_blocked,
        "fitnessIssues": blocked_issues,
        "departureKind": seat.departure_kind,
        "departureNarrative": seat.departure_narrative,
        "departedAt": _iso(seat.departed_at),
    }


def _public_seat_payload(request: Request, seat: PlayTableSeatRecord) -> dict:
    account = request.app.state.account_store.get_by_id(seat.player_account_id)
    return {
        "displayName": account.qq_user_id if account is not None else seat.player_account_id,
        "inviteStatus": seat.invite_status,
        "ready": seat.ready,
    }


def _card_payload(card: CharacterCardRecord) -> dict:
    return {
        "id": card.id,
        "name": card.name,
        "sheet": card.sheet,
        "seriesId": card.series_id,
        "ruleVersionRef": card.rule_version_ref,
        "forkedFrom": card.forked_from,
        "retired": card.retired,
    }


def _bound_entry_payload(bound) -> Any:
    entry = bound.entry
    if entry.payload_kind == "text":
        return entry.payload_text
    if entry.payload_kind == "blob":
        return base64.b64encode(entry.payload_blob or b"").decode("ascii")
    return entry.payload_json


def _strip_secret_objectives(value: Any) -> Any:
    if isinstance(value, dict):
        projected = {}
        for key, nested in value.items():
            if key == "secretObjective":
                continue
            cleaned = _strip_secret_objectives(nested)
            if isinstance(nested, (dict, list)) and nested and not cleaned:
                continue
            projected[key] = cleaned
        return projected
    if isinstance(value, list):
        projected = []
        for nested in value:
            cleaned = _strip_secret_objectives(nested)
            if isinstance(nested, (dict, list)) and nested and not cleaned:
                continue
            projected.append(cleaned)
        return projected
    return value


def _player_safe_entry_payload(bound) -> dict:
    payload = _bound_entry_payload(bound)
    if bound.binding.document in {"lobby", "player-setup"}:
        payload = _strip_secret_objectives(payload)
    return {
        "document": bound.binding.document,
        "documentKey": bound.binding.document_key,
        "documentRole": bound.binding.document_role,
        "payloadKind": bound.entry.payload_kind,
        "payload": payload,
    }


def _player_safe_entries(request: Request, version_id: str):
    return player_safe_content_entries(
        request.app.state.content_entry_store.entries_for_version(version_id)
    )


def _casting_options(entries) -> list[dict]:
    raw_options = None
    pregens: dict = {}
    for bound in entries:
        if bound.binding.document != "player-setup":
            continue
        payload = _strip_secret_objectives(_bound_entry_payload(bound))
        key = bound.binding.document_key
        if key == "playerSetup" and isinstance(payload, dict):
            candidate = payload.get("castingOptions")
            if isinstance(candidate, list):
                raw_options = candidate
        elif key == "castingOptions" and isinstance(payload, list):
            raw_options = payload
        elif key == "pregenCharacters" and isinstance(payload, dict):
            pregens = payload
        elif key == "$" and isinstance(payload, dict):
            player_setup = payload.get("playerSetup")
            candidate = (
                player_setup.get("castingOptions")
                if isinstance(player_setup, dict)
                else payload.get("castingOptions")
            )
            if isinstance(candidate, list):
                raw_options = candidate
            carrier = payload.get("pregenCharacters")
            if isinstance(carrier, dict):
                pregens = carrier
    if raw_options is None:
        return []
    normalized = []
    for option in raw_options:
        if not isinstance(option, dict):
            continue
        option_id = option.get("id")
        kind = option.get("kind")
        if not isinstance(option_id, str) or kind not in {
            "pregen",
            "archetype",
            "self-build",
        }:
            continue
        label = option.get("label") or option.get("name") or option_id
        item = {"id": option_id, "label": str(label), "kind": kind}
        for field in (
            "descriptionSpoilerFree",
            "hardRequirements",
            "recommendedRequirements",
            "statStandard",
            "contentRefs",
            "leverage",
            "entryRefs",
            "strongStartRef",
        ):
            if field in option:
                item[field] = deepcopy(option[field])
        creation = option.get("characterCreation")
        if isinstance(creation, dict):
            for field in (
                "hardRequirements",
                "recommendedRequirements",
                "statStandard",
            ):
                if field in creation and field not in item:
                    item[field] = deepcopy(creation[field])
        template = None
        for candidate in (
            option.get("template"),
            option.get("sheet"),
            creation.get("template") if isinstance(creation, dict) else None,
            creation.get("defaults") if isinstance(creation, dict) else None,
        ):
            if isinstance(candidate, dict):
                template = deepcopy(candidate)
                break
        if template is None and isinstance(option.get("stats"), dict):
            template = {"stats": deepcopy(option["stats"])}
        if kind == "archetype":
            item["template"] = template or {}
        pregen_ref = option.get("pregenRef")
        if kind == "pregen" and isinstance(pregen_ref, str):
            item["pregenRef"] = pregen_ref
            carrier = pregens.get(pregen_ref)
            if (
                isinstance(carrier, dict)
                and isinstance(carrier.get("name"), str)
                and isinstance(carrier.get("sheet"), dict)
            ):
                item["pregen"] = {
                    "name": carrier["name"],
                    "sheet": deepcopy(carrier["sheet"]),
                }
        normalized.append(item)
    return normalized


def _scenario_version_record(
    request: Request,
    version_id: str,
) -> ScenarioVersionRecord | None:
    cache = getattr(request.state, "_platform_scenario_versions", None)
    if cache is None or version_id not in cache:
        _prime_scenario_versions(request, [version_id])
        cache = request.state._platform_scenario_versions
    return cache[version_id]


def _prime_scenario_versions(request: Request, version_ids: list[str]) -> None:
    cache = getattr(request.state, "_platform_scenario_versions", None)
    if cache is None:
        cache = {}
        request.state._platform_scenario_versions = cache
    missing_ids = [
        version_id for version_id in dict.fromkeys(version_ids) if version_id not in cache
    ]
    if not missing_ids:
        return
    versions = request.app.state.library_service.scenarios.versions_by_id(missing_ids)
    for version_id in missing_ids:
        cache[version_id] = versions.get(version_id)


def _package_version_payload(request: Request, version_id: str) -> dict:
    cache = getattr(request.state, "_platform_package_version_payloads", None)
    if cache is None:
        cache = {}
        request.state._platform_package_version_payloads = cache
    if version_id not in cache:
        _prime_package_version_payloads(request, [version_id])
    return cache[version_id]


def _prime_package_version_payloads(request: Request, version_ids: list[str]) -> None:
    cache = getattr(request.state, "_platform_package_version_payloads", None)
    if cache is None:
        cache = {}
        request.state._platform_package_version_payloads = cache
    missing_ids = [
        version_id for version_id in dict.fromkeys(version_ids) if version_id not in cache
    ]
    if not missing_ids:
        return
    store = request.app.state.library_service.content_packages
    versions = store.versions_by_id(missing_ids)
    packages = store.packages_by_id([version.package_id for version in versions.values()])
    for version_id in missing_ids:
        version = versions.get(version_id)
        if version is None:
            cache[version_id] = {
                "id": version_id,
                "name": version_id,
                "version": None,
                "majorUpgrade": False,
            }
            continue
        package = packages.get(version.package_id)
        cache[version_id] = {
            "id": version.id,
            "packageId": version.package_id,
            "name": package.name if package is not None else version.package_id,
            "version": version.version,
            "majorUpgrade": version.major_upgrade,
            "preservePrevious": version.preserve_previous,
        }


def _prime_node_payloads(request: Request, table: PlayTableRecord, nodes: list) -> None:
    actual_nodes = [node for node in nodes if node is not None]
    children_cache = getattr(request.state, "_platform_card_node_children", None)
    if children_cache is None:
        children_cache = {}
        request.state._platform_card_node_children = children_cache
    missing_node_ids = [node.id for node in actual_nodes if node.id not in children_cache]
    children_cache.update(request.app.state.card_node_store.children_by_parent(missing_node_ids))
    scenario_version_ids = [table.scenario_version_id]
    scenario_version_ids.extend(
        node.scenario_version_id for node in actual_nodes if node.scenario_version_id is not None
    )
    _prime_scenario_versions(request, scenario_version_ids)
    scenario_versions = request.state._platform_scenario_versions
    version_ids = []
    for scenario_version_id in dict.fromkeys(scenario_version_ids):
        version = scenario_versions.get(scenario_version_id)
        if version is not None:
            version_ids.extend(version.rule_stack)
            version_ids.extend(version.background_stack)
    version_ids.extend(
        node.rule_version_ref for node in actual_nodes if node.rule_version_ref is not None
    )
    _prime_package_version_payloads(request, version_ids)


def _node_payload(request: Request, node, *, needs_adaptation: bool = False, card=None) -> dict:
    if node is None:
        return {}
    if card is None:
        card = request.app.state.character_card_store.get(node.card_id)
    children_cache = getattr(request.state, "_platform_card_node_children", None)
    if children_cache is not None and node.id in children_cache:
        children = children_cache[node.id]
    else:
        children = request.app.state.card_node_store.children_of(node.id)
    scenario_version = (
        _scenario_version_record(request, node.scenario_version_id)
        if node.scenario_version_id is not None
        else None
    )
    return {
        "id": node.id,
        "cardId": node.card_id,
        "cardName": card.name if card is not None else None,
        "parentId": node.parent_id,
        "kind": node.kind,
        "sheet": node.sheet,
        "ruleVersionRef": node.rule_version_ref,
        "scenarioVersionId": node.scenario_version_id,
        "ruleVersion": (
            _package_version_payload(request, node.rule_version_ref)
            if node.rule_version_ref is not None
            else None
        ),
        "versionSpectrum": (
            _version_spectrum_payload(request, scenario_version)
            if scenario_version is not None
            else None
        ),
        "sourceTableId": node.source_table_id,
        "experience": node.experience,
        "needsAdaptation": needs_adaptation,
        "isLeaf": not children,
        "childIds": [child.id for child in children],
    }


def _working_copy_payload(
    request: Request,
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
    *,
    source=None,
) -> dict | None:
    if seat.source_node_id is None or seat.working_sheet is None:
        return None
    if source is None:
        source = request.app.state.card_node_store.get(seat.source_node_id)
    _prime_node_payloads(request, table, [source])
    return {
        "cardId": seat.card_id,
        "sourceNodeId": seat.source_node_id,
        "sourceNode": _node_payload(request, source) if source is not None else None,
        "sheet": seat.working_sheet,
        "ruleVersionRef": seat.working_rule_version_ref,
        "revision": seat.working_revision,
        "contextRevision": seat.working_context_revision,
    }


def _assist_message_payload(message) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "text": message.text,
        "createdAt": message.created_at.isoformat(),
    }


def _snapshot_payload(snapshot: CardSnapshotRecord) -> dict:
    return {
        "id": snapshot.id,
        "cardId": snapshot.card_id,
        "tableId": snapshot.table_id,
        "sheet": snapshot.sheet,
        "takenAt": snapshot.taken_at.isoformat(),
    }


def _start_payload(result: StartResult) -> dict:
    return {
        "id": result.table.id,
        "status": result.table.status,
        "snapshots": [_snapshot_payload(snapshot) for snapshot in result.snapshots],
    }


def _departure_payload(record) -> dict:
    return {
        "id": record.id,
        "tableId": record.table_id,
        "seatId": record.seat_id,
        "status": record.status,
        "options": [{"text": option["text"], "kind": option["kind"]} for option in record.options],
        "expiresAt": record.expires_at.isoformat(),
    }


async def _send_table_group_message(request: Request, table: PlayTableRecord, text: str) -> None:
    await request.app.state.napcat_dispatcher.send_action(
        onebot_action(
            "send_group_msg",
            {"group_id": int(table.group_id), "message": text},
        )
    )


async def _deliver_table_invitation(
    request: Request,
    table: PlayTableRecord,
    seat: PlayTableSeatRecord,
    *,
    qq_user_id: str,
    initial_password: str | None,
    now: datetime,
) -> PlayTableSeatRecord:
    scenario = await asyncio.to_thread(
        request.app.state.table_service.scenario_for_table,
        table,
    )
    message = table_invite_private_message(
        table_id=table.id,
        scenario_name=scenario.name,
        url=(
            f"{request.app.state.settings.public_base_url.rstrip('/')}/platform/tables/{table.id}"
        ),
        qq_user_id=qq_user_id,
        initial_password=initial_password,
    )
    result = await request.app.state.napcat_dispatcher.send_action(
        onebot_action(
            "send_private_msg",
            {"user_id": int(qq_user_id), "message": message},
        )
    )
    reachable = bool(getattr(result, "ok", False))
    delivered = await asyncio.to_thread(
        request.app.state.play_table_seat_store.set_reachable,
        seat.id,
        reachable,
        now=now,
    )
    if not reachable:
        await request.app.state.napcat_dispatcher.send_action(
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(table.group_id),
                    "message": table_invite_fallback_message(qq_user_id),
                },
            )
        )
    return delivered


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _participant_seat(request: Request, table_id: str, account_id: str):
    table = request.app.state.play_table_store.get(table_id)
    seat = request.app.state.play_table_seat_store.get_by_player(table_id, account_id)
    if table is None or seat is None or seat.invite_status == "removed":
        raise HTTPException(status_code=404, detail="not_found")
    return table, seat


def _host_table(request: Request, table_id: str, account_id: str):
    table = request.app.state.play_table_store.get(table_id)
    if table is None or table.host_account_id != account_id:
        raise HTTPException(status_code=404, detail="not_found")
    return table


def _lobby_table(request: Request, table_id: str, account_id: str):
    table = request.app.state.play_table_store.get(table_id)
    if table is None:
        raise HTTPException(status_code=404, detail="not_found")
    if table.host_account_id == account_id:
        return table
    seat = request.app.state.play_table_seat_store.get_by_player(table_id, account_id)
    if seat is None or seat.invite_status not in {"invited", "accepted"}:
        raise HTTPException(status_code=404, detail="not_found")
    return table


def _historical_group_ids(request: Request, account_id: str) -> set[str]:
    table_service = request.app.state.table_service
    group_ids = {
        table.group_id for table in table_service.tables.list_by_host(account_id)
    }
    for seat in table_service.seats.list_by_player(account_id):
        if seat.invite_status != "accepted" and seat.departed_at is None:
            continue
        table = table_service.tables.get(seat.table_id)
        if table is not None:
            group_ids.add(table.group_id)
    return group_ids


@router.get("/open-options")
def open_options(request: Request, account: PlatformAccount):
    table_service = request.app.state.table_service
    historical_group_ids = _historical_group_ids(request, account.id)
    groups = []
    for group in table_service.groups.list_all():
        if group.group_id not in historical_group_ids:
            continue
        scenarios = []
        context = viewer_context(account, {group.group_id})
        for scenario in sorted(
            table_service.library.list_visible_scenarios(context),
            key=lambda item: (item.name, item.id),
        ):
            version = table_service.library.scenarios.latest_version(scenario.id)
            if version is None:
                continue
            try:
                table_service._default_canon_node(scenario)
            except TableError:
                continue
            scenarios.append(
                {
                    "id": scenario.id,
                    "shareCode": scenario.share_code,
                    "name": scenario.name,
                    "summary": scenario.summary,
                    "latestVersion": version.version,
                    "minPlayers": version.min_players,
                    "maxPlayers": version.max_players,
                }
            )
        groups.append({"groupId": group.group_id, "scenarios": scenarios})
    return {"groups": groups}


@router.post("/open")
def open_table(
    payload: OpenTableRequest,
    request: Request,
    account: PlatformAccount,
):
    if payload.group_id not in _historical_group_ids(request, account.id):
        raise HTTPException(status_code=403, detail="group_membership_unproven")
    try:
        table = request.app.state.table_service.open_table(
            account.id,
            payload.group_id,
            payload.share_code,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _table_payload(request, table)


@router.get("/mine")
def mine(request: Request, account: PlatformAccount):
    invitations = []
    for seat in request.app.state.play_table_seat_store.list_by_player(account.id):
        if seat.invite_status == "removed":
            continue
        table = request.app.state.play_table_store.get(seat.table_id)
        if table is not None:
            invitations.append(
                {**_table_payload(request, table), "seat": _seat_payload(request, seat)}
            )
    return {
        "invitations": invitations,
        "hostedTables": [
            _table_payload(request, table)
            for table in request.app.state.play_table_store.list_by_host(account.id)
        ],
    }


@router.post("/{table_id}/respond")
def respond(table_id: str, payload: RespondRequest, request: Request, account: PlatformAccount):
    table, _ = _participant_seat(request, table_id, account.id)
    try:
        if payload.card_choice is not None:
            seat = request.app.state.card_service.accept_reopen(
                account.id,
                table_id,
                choice=payload.card_choice,
                node_id=payload.node_id,
                now=platform_now(request),
            )
            return {
                "seat": _seat_payload(request, seat),
                "workingCopy": _working_copy_payload(request, table, seat),
            }
        seat = request.app.state.table_service.respond(
            account.id,
            table_id,
            accept=payload.accept,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.get("/{table_id}/lobby")
def lobby(table_id: str, request: Request, account: PlatformAccount):
    table = _lobby_table(request, table_id, account.id)
    try:
        scenario = request.app.state.table_service.scenario_for_table(table)
    except TableError as error:
        _raise_table_http_error(error)
    entries = _player_safe_entries(request, table.scenario_version_id)
    payload = {
        "table": _table_payload(request, table),
        "contentMode": scenario_content_mode(request, table.scenario_version_id),
        "summary": scenario.summary,
        "contentEntries": [_player_safe_entry_payload(entry) for entry in entries],
    }
    casting_options = _casting_options(entries)
    if casting_options:
        payload["castingOptions"] = casting_options
    return payload


@router.get("/{table_id}/preparation")
def preparation(table_id: str, request: Request, account: PlatformAccount):
    table, seat = _participant_seat(request, table_id, account.id)
    try:
        cards = request.app.state.card_service.usable_cards(account.id, table.id)
        usable_nodes = request.app.state.card_service.usable_nodes(account.id, table.id)
        version = request.app.state.table_service.scenario_version_for_table(table)
    except TableError as error:
        _raise_table_http_error(error)
    source = (
        request.app.state.card_node_store.get(seat.source_node_id)
        if seat.source_node_id is not None
        else None
    )
    _prime_node_payloads(
        request,
        table,
        [*[item.node for item in usable_nodes], source],
    )
    return {
        "table": _table_payload(request, table),
        "seat": _seat_payload(request, seat),
        "usableCards": [_card_payload(card) for card in cards],
        "usableNodes": [
            _node_payload(
                request,
                item.node,
                needs_adaptation=item.needs_adaptation,
                card=item.card,
            )
            for item in usable_nodes
        ],
        "workingCopy": _working_copy_payload(request, table, seat, source=source),
        "publicSeats": sorted(
            (
                _public_seat_payload(request, candidate)
                for candidate in request.app.state.play_table_seat_store.seats_for(table.id)
            ),
            key=lambda item: item["displayName"],
        ),
        "deadlineAt": table.deadline_at.isoformat(),
        "minPlayers": version.min_players,
        "maxPlayers": version.max_players,
    }


def _settlement_decision_payload(record) -> dict:
    growth = (
        record.options[0].get("_cardGrowthProposals")
        if record.options and isinstance(record.options[0], dict)
        else None
    )
    return {
        "tableId": record.table_id,
        "decisionId": record.id,
        "kind": None,
        "narrative": None,
        "options": [{"text": option["text"], "kind": option["kind"]} for option in record.options],
        "cardGrowthProposals": _public_growth_proposals(growth),
        "expiresAt": record.expires_at.isoformat(),
    }


def _settlement_trigger_payload(result) -> dict:
    return {
        "tableId": result.table_id,
        "decisionId": result.decision_id,
        "kind": result.kind,
        "narrative": result.narrative,
        "options": [{"text": option.text, "kind": option.kind} for option in result.options],
        "cardGrowthProposals": _public_growth_proposals(result.card_growth_proposals),
        "expiresAt": _iso(result.expires_at),
    }


def _public_growth_proposals(value) -> dict:
    if not isinstance(value, dict):
        return {}
    return {
        seat_id: {
            key: item
            for key, item in proposal.items()
            if key != "_invalid"
        }
        for seat_id, proposal in value.items()
        if isinstance(seat_id, str) and isinstance(proposal, dict)
    }


def _achievement_definition_payload(definition: dict) -> dict:
    return {
        "id": definition["definitionId"],
        "name": definition["name"],
        "condition": definition["condition"],
        "hidden": definition["hidden"],
    }


def _achievement_award_payload(record) -> dict:
    return {
        "id": record.id,
        "definitionId": record.definition_id,
        "playerAccountId": record.player_account_id,
        "tableId": record.table_id,
        "seatId": record.seat_id,
        "source": record.source,
        "reason": record.reason,
        "awardedByAccountId": record.awarded_by_account_id,
        "awardedAt": record.awarded_at.isoformat(),
        "revokedAt": _iso(record.revoked_at),
        "revokedByAccountId": record.revoked_by_account_id,
    }


@router.get("/{table_id}/settlement")
def settlement(table_id: str, request: Request, account: PlatformAccount):
    try:
        return request.app.state.settlement_visibility_service.read_settlement(
            account.id,
            table_id,
        )
    except TableError as error:
        _raise_table_http_error(error)


@router.post("/{table_id}/settlement")
async def request_settlement(
    table_id: str,
    request: Request,
    account: PlatformAccount,
):
    table = _host_table(request, table_id, account.id)
    now = platform_now(request)
    try:
        result = await asyncio.to_thread(
            request.app.state.table_settlement_service.request,
            account.id,
            table.id,
            now=now,
        )
        if result.decision_id is not None and result.kind is None:
            return {**_settlement_trigger_payload(result), "settlement": None}
        if result.kind not in {"settled", "aborted"}:
            raise TableError("invalid_settlement_kind")
        await asyncio.to_thread(
            request.app.state.table_settlement_service.settle,
            account.id,
            table.id,
            kind=result.kind,
            ending_narrative=result.narrative,
            card_growth_proposals=result.card_growth_proposals,
            now=now,
        )
        visible = await asyncio.to_thread(
            request.app.state.settlement_visibility_service.read_settlement,
            account.id,
            table.id,
        )
    except TableError as error:
        _raise_table_http_error(error)
    await _send_table_group_message(
        request,
        table,
        table_settlement_announcement(table.id, result.kind),
    )
    return {**_settlement_trigger_payload(result), "settlement": visible}


@router.post("/{table_id}/settlement/confirm")
async def confirm_settlement(
    table_id: str,
    payload: SettlementConfirmRequest,
    request: Request,
    account: PlatformAccount,
):
    table = _host_table(request, table_id, account.id)
    selection: int | str = (
        payload.selection if payload.selection is not None else payload.custom_text or ""
    )
    now = platform_now(request)
    try:
        result = await asyncio.to_thread(
            request.app.state.table_settlement_service.confirm,
            account.id,
            table.id,
            selection=selection,
            now=now,
        )
        if result.kind not in {"settled", "aborted"}:
            raise TableError("invalid_settlement_kind")
        await asyncio.to_thread(
            request.app.state.table_settlement_service.settle,
            account.id,
            table.id,
            kind=result.kind,
            ending_narrative=result.narrative,
            card_growth_proposals=result.card_growth_proposals,
            now=now,
        )
        visible = await asyncio.to_thread(
            request.app.state.settlement_visibility_service.read_settlement,
            account.id,
            table.id,
        )
    except TableError as error:
        _raise_table_http_error(error)
    if result.narrative:
        await _send_table_group_message(request, table, result.narrative)
    await _send_table_group_message(
        request,
        table,
        table_settlement_announcement(table.id, result.kind),
    )
    return {**_settlement_trigger_payload(result), "settlement": visible}


@router.post("/{table_id}/achievements", status_code=status.HTTP_201_CREATED)
async def add_achievement(
    table_id: str,
    payload: AchievementAddRequest,
    request: Request,
    account: PlatformAccount,
):
    _host_table(request, table_id, account.id)
    try:
        award = await asyncio.to_thread(
            request.app.state.achievement_service.add_by_host,
            account.id,
            table_id,
            payload.seat_id,
            payload.definition_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _achievement_award_payload(award)


@router.post("/{table_id}/achievements/{award_id}/revoke")
async def revoke_achievement(
    table_id: str,
    award_id: str,
    request: Request,
    account: PlatformAccount,
):
    _host_table(request, table_id, account.id)
    try:
        award = await asyncio.to_thread(
            request.app.state.achievement_service.revoke_by_host,
            account.id,
            table_id,
            award_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _achievement_award_payload(award)


@router.get("/{table_id}/usable-nodes")
def usable_nodes(table_id: str, request: Request, account: PlatformAccount):
    table, seat = _participant_seat(request, table_id, account.id)
    try:
        nodes = request.app.state.card_service.usable_nodes(account.id, table.id)
    except TableError as error:
        _raise_table_http_error(error)
    _prime_node_payloads(request, table, [item.node for item in nodes])
    return {
        "table": _table_payload(request, table),
        "seat": _seat_payload(request, seat),
        "nodes": [
            _node_payload(
                request,
                item.node,
                needs_adaptation=item.needs_adaptation,
                card=item.card,
            )
            for item in nodes
        ],
    }


@router.post("/{table_id}/enter-with-node")
def enter_with_node(
    table_id: str,
    payload: NodeEntryRequest,
    request: Request,
    account: PlatformAccount,
):
    table, _ = _participant_seat(request, table_id, account.id)
    try:
        seat = request.app.state.card_service.enter_with_node(
            account.id,
            table_id,
            payload.node_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "seat": _seat_payload(request, seat),
        "workingCopy": _working_copy_payload(request, table, seat),
    }


@router.get("/{table_id}/working-copy")
def read_working_copy(table_id: str, request: Request, account: PlatformAccount):
    table, seat = _participant_seat(request, table_id, account.id)
    if seat.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    return {
        "table": _table_payload(request, table),
        "seat": _seat_payload(request, seat),
        "workingCopy": _working_copy_payload(request, table, seat),
    }


@router.post("/{table_id}/working-copy")
def update_working_copy(
    table_id: str,
    payload: WorkingCopyRequest,
    request: Request,
    account: PlatformAccount,
):
    table, current = _participant_seat(request, table_id, account.id)
    if current.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    try:
        seat = request.app.state.card_service.update_working_copy(
            account.id,
            table_id,
            payload.sheet,
            expected_revision=payload.expected_revision,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "seat": _seat_payload(request, seat),
        "workingCopy": _working_copy_payload(request, table, seat),
    }


@router.get("/{table_id}/upgrade-options")
def upgrade_options(
    table_id: str,
    request: Request,
    account: PlatformAccount,
    target_version_id: str | None = Query(default=None, alias="targetVersionId"),
):
    table, seat = _participant_seat(request, table_id, account.id)
    if seat.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    if seat.card_id is None:
        raise HTTPException(status_code=400, detail="seat_working_copy_not_set")
    version = request.app.state.table_service.scenario_version_for_table(table)
    options = []
    for version_id in version.rule_stack:
        try:
            chain = request.app.state.card_service.migration_chain(
                account.id,
                table_id,
                seat.card_id,
                version_id,
            )
        except TableError as error:
            if error.reason == "card_upgrade_target_invalid":
                continue
            _raise_table_http_error(error)
        options.append(
            {
                "targetVersion": _package_version_payload(request, version_id),
                "migrationChain": chain,
            }
        )
    selected = next(
        (item for item in options if item["targetVersion"]["id"] == target_version_id), None
    )
    if target_version_id is not None and selected is None:
        raise HTTPException(status_code=400, detail="card_upgrade_target_invalid")
    return {
        "options": options,
        "targetVersion": selected["targetVersion"] if selected else None,
        "migrationChain": selected["migrationChain"] if selected else None,
        "workingRevision": seat.working_revision,
    }


@router.post("/{table_id}/adapt")
def adapt_working_copy(
    table_id: str,
    payload: AdaptRequest,
    request: Request,
    account: PlatformAccount,
):
    table, current = _participant_seat(request, table_id, account.id)
    if current.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    if current.card_id is None:
        raise HTTPException(status_code=400, detail="seat_working_copy_not_set")
    try:
        chain = request.app.state.card_service.migration_chain(
            account.id,
            table_id,
            current.card_id,
            payload.target_version_id,
        )
        seat = request.app.state.card_service.adapt_working_copy(
            account.id,
            table_id,
            payload.sheet,
            payload.target_version_id,
            now=platform_now(request),
            expected_card_id=current.card_id,
            expected_revision=payload.expected_revision,
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "seat": _seat_payload(request, seat),
        "workingCopy": _working_copy_payload(request, table, seat),
        "targetVersion": _package_version_payload(request, payload.target_version_id),
        "migrationChain": chain,
    }


@router.post("/{table_id}/upgrade-card")
def upgrade_card(
    table_id: str,
    payload: UpgradeCardRequest,
    request: Request,
    account: PlatformAccount,
):
    table, current = _participant_seat(request, table_id, account.id)
    if current.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    try:
        chain = request.app.state.card_service.migration_chain(
            account.id,
            table_id,
            payload.card_id,
            payload.target_version_id,
        )
        seat = request.app.state.card_service.upgrade_card(
            account.id,
            table_id,
            payload.card_id,
            payload.sheet,
            payload.target_version_id,
            expected_revision=payload.expected_revision,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "seat": _seat_payload(request, seat),
        "workingCopy": _working_copy_payload(request, table, seat),
        "targetVersion": _package_version_payload(request, payload.target_version_id),
        "migrationChain": chain,
    }


@router.post("/{table_id}/safety")
def save_safety(table_id: str, payload: SafetyRequest, request: Request, account: PlatformAccount):
    text = payload.text if payload.text is not None else payload.notes
    try:
        seat = request.app.state.table_service.set_safety_notes(
            account.id,
            table_id,
            text,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {"seatId": seat.id, "text": seat.safety_notes, "notes": seat.safety_notes}


@router.get("/{table_id}/safety")
def read_safety(table_id: str, request: Request, account: PlatformAccount):
    _, seat = _participant_seat(request, table_id, account.id)
    if seat.player_account_id != account.id:
        raise HTTPException(status_code=404, detail="not_found")
    return {"seatId": seat.id, "text": seat.safety_notes, "notes": seat.safety_notes}


@router.get("/{table_id}/safety-merged")
def safety_merged(table_id: str, request: Request, account: PlatformAccount):
    try:
        entries = request.app.state.table_service.merged_safety_view(account.id, table_id)
    except TableError as error:
        _raise_table_http_error(error)
    return {"items": entries, "entries": entries}


@router.get("/{table_id}/card-assist")
def card_assist_history(table_id: str, request: Request, account: PlatformAccount):
    try:
        history = request.app.state.card_assist_service.history(account.id, table_id)
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "messages": [_assist_message_payload(message) for message in history.messages],
        "cardDraft": history.card_draft,
    }


@router.post("/{table_id}/card-assist")
async def card_assist_send(
    table_id: str,
    payload: CardAssistRequest,
    request: Request,
    account: PlatformAccount,
):
    text = payload.text if payload.text is not None else payload.message
    if text is None:
        raise HTTPException(status_code=400, detail="invalid_card_assist_message")
    adaptation_context = None
    if payload.target_version_id is not None:
        _, current = _participant_seat(request, table_id, account.id)
        if (
            current.invite_status != "accepted"
            or current.card_id is None
            or current.source_node_id is None
            or current.working_sheet is None
            or current.working_rule_version_ref is None
            or current.working_revision != payload.expected_revision
        ):
            raise HTTPException(status_code=400, detail="card_adaptation_context_changed")
        try:
            chain = request.app.state.card_service.migration_chain(
                account.id,
                table_id,
                current.card_id,
                payload.target_version_id,
            )
        except TableError as error:
            if error.reason == "card_not_usable":
                raise HTTPException(
                    status_code=400,
                    detail="card_adaptation_context_changed",
                ) from error
            _raise_table_http_error(error)
        target = _package_version_payload(request, payload.target_version_id)
        adaptation_context = CardAssistAdaptationContext(
            target_version_id=target["id"],
            target_package_id=target["packageId"],
            target_package_name=target["name"],
            target_package_version=target["version"],
            migration_steps=chain["steps"],
            expected_card_id=current.card_id,
            expected_source_node_id=current.source_node_id,
            expected_working_rule_version_ref=current.working_rule_version_ref,
            expected_working_context_revision=current.working_context_revision,
            expected_working_revision=payload.expected_revision,
        )
    try:
        reply = await request.app.state.card_assist_service.send(
            account.id,
            table_id,
            text,
            now=platform_now(request),
            adaptation_context=adaptation_context,
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "message": _assist_message_payload(reply.message),
        "text": reply.text,
        "cardDraft": reply.card_draft,
    }


@router.post("/{table_id}/fork-card", status_code=status.HTTP_201_CREATED)
def fork_card(
    table_id: str,
    payload: ForkCardRequest,
    request: Request,
    account: PlatformAccount,
):
    table, _ = _participant_seat(request, table_id, account.id)
    scenario = request.app.state.table_service.scenario_for_table(table)
    version = request.app.state.table_service.scenario_version_for_table(table)
    series_id = payload.series_id if payload.series_id is not None else scenario.series_id
    rule_version_ref = payload.rule_version_ref
    if rule_version_ref is None and version.rule_stack:
        rule_version_ref = version.rule_stack[0]
    try:
        card = request.app.state.card_service.fork_card(
            account.id,
            payload.source_card_id,
            series_id=series_id,
            rule_version_ref=rule_version_ref,
            name=payload.name,
            sheet=payload.sheet,
            now=platform_now(request),
            source_scenario_version_id=version.id,
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {"card": _card_payload(card), "forkedFrom": card.forked_from}


@router.post("/{table_id}/cards", status_code=status.HTTP_201_CREATED)
def create_card(
    table_id: str,
    payload: CreateCardRequest,
    request: Request,
    account: PlatformAccount,
):
    table, seat = _participant_seat(request, table_id, account.id)
    if seat.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    scenario = request.app.state.table_service.scenario_for_table(table)
    version = request.app.state.table_service.scenario_version_for_table(table)
    if not _rule_ref_matches(payload.rule_version_ref, version.rule_stack):
        raise HTTPException(status_code=400, detail="card_version_mismatch")
    try:
        card = request.app.state.card_service.create_card(
            account.id,
            series_id=scenario.series_id,
            name=payload.name,
            sheet=payload.sheet,
            rule_version_ref=payload.rule_version_ref,
            now=platform_now(request),
            source_scenario_version_id=version.id,
        )
        assigned = request.app.state.card_service.assign_card(
            account.id,
            table.id,
            card.id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {"card": _card_payload(card), "seat": _seat_payload(request, assigned)}


@router.post("/{table_id}/cast", status_code=status.HTTP_201_CREATED)
def cast_pregen(
    table_id: str,
    payload: CastRequest,
    request: Request,
    account: PlatformAccount,
):
    table, seat = _participant_seat(request, table_id, account.id)
    if seat.invite_status != "accepted":
        raise HTTPException(status_code=400, detail="invite_not_accepted")
    entries = _player_safe_entries(request, table.scenario_version_id)
    option = next(
        (
            candidate
            for candidate in _casting_options(entries)
            if candidate["id"] == payload.option_id
        ),
        None,
    )
    if option is None or option["kind"] != "pregen":
        raise HTTPException(status_code=400, detail="invalid_casting_option")
    pregen = option.get("pregen")
    if not isinstance(pregen, dict) or not isinstance(pregen.get("sheet"), dict):
        raise HTTPException(status_code=400, detail="pregen_unavailable")

    scenario = request.app.state.table_service.scenario_for_table(table)
    version = request.app.state.table_service.scenario_version_for_table(table)
    sheet = deepcopy(pregen["sheet"])
    sheet["trpgProvenance"] = {
        "kind": "scenario-pregen",
        "scenarioVersionId": version.id,
        "castingOptionId": option["id"],
        "pregenRef": option["pregenRef"],
    }
    rule_version_ref = version.rule_stack[0] if version.rule_stack else None
    now = platform_now(request)
    try:
        card = request.app.state.card_service.create_card(
            account.id,
            series_id=scenario.series_id,
            name=pregen["name"],
            sheet=sheet,
            rule_version_ref=rule_version_ref,
            now=now,
            source_scenario_version_id=version.id,
        )
        assigned = request.app.state.card_service.assign_card(
            account.id,
            table.id,
            card.id,
            now=now,
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "card": _card_payload(card),
        "seat": _seat_payload(request, assigned),
        "workingCopy": _working_copy_payload(request, table, assigned),
    }


@router.post("/{table_id}/assign-card")
def assign_card(
    table_id: str,
    payload: AssignCardRequest,
    request: Request,
    account: PlatformAccount,
):
    _participant_seat(request, table_id, account.id)
    try:
        seat = request.app.state.card_service.assign_card(
            account.id,
            table_id,
            payload.card_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.post("/{table_id}/ready")
def ready(table_id: str, payload: ReadyRequest, request: Request, account: PlatformAccount):
    _participant_seat(request, table_id, account.id)
    try:
        seat = request.app.state.card_service.set_ready(
            account.id,
            table_id,
            payload.ready,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.post("/{table_id}/override-fitness")
def override_fitness(
    table_id: str,
    payload: FitnessOverrideRequest,
    request: Request,
    account: PlatformAccount,
):
    _host_table(request, table_id, account.id)
    try:
        seat = request.app.state.card_assist_service.override_fitness(
            account.id,
            table_id,
            payload.seat_id,
            expected_revision=payload.expected_revision,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.get("/{table_id}/console")
def console(table_id: str, request: Request, account: PlatformAccount):
    table = _host_table(request, table_id, account.id)
    audits = request.app.state.play_table_audit_store.list_for_table(table.id)
    departure = request.app.state.play_table_departure_store.pending_for_table(table.id)
    settlement_decision = request.app.state.play_table_settlement_decision_store.pending_for_table(
        table.id
    )
    settlement_payload = None
    if table.status in {"settled", "aborted"}:
        try:
            settlement_payload = request.app.state.settlement_visibility_service.read_settlement(
                account.id,
                table.id,
            )
        except TableError as error:
            _raise_table_http_error(error)
    definitions = request.app.state.achievement_service.applicable_definitions(table.id)
    if table.status not in {"settled", "aborted"}:
        # 隐藏成就的达成条件在结团前不得向 host 剧透(验收 m4)。
        definitions = [item for item in definitions if not item["hidden"]]
    return {
        "table": _table_payload(request, table),
        "seats": [
            _seat_payload(request, seat, audits=audits)
            for seat in request.app.state.play_table_seat_store.seats_for(table.id)
        ],
        "departure": _departure_payload(departure) if departure is not None else None,
        "settlementDecision": (
            _settlement_decision_payload(settlement_decision)
            if settlement_decision is not None
            else None
        ),
        "settlement": settlement_payload,
        "achievementDefinitions": [
            _achievement_definition_payload(definition) for definition in definitions
        ],
    }


@router.post("/{table_id}/config")
def configure(
    table_id: str,
    payload: ConfigRequest,
    request: Request,
    account: PlatformAccount,
):
    _host_table(request, table_id, account.id)
    kwargs = {
        "host_plays": payload.host_plays,
        "deadline_at": payload.deadline_at,
        "now": platform_now(request),
    }
    if "canon_node_id" in payload.model_fields_set:
        kwargs["canon_node_id"] = payload.canon_node_id
    try:
        table = request.app.state.table_service.update_config(
            account.id,
            table_id,
            **kwargs,
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _table_payload(request, table)


@router.post("/{table_id}/invite", status_code=status.HTTP_201_CREATED)
async def invite(
    table_id: str,
    payload: InviteRequest,
    request: Request,
    account: PlatformAccount,
):
    table = _host_table(request, table_id, account.id)
    try:
        invitation = request.app.state.table_service.invite(
            account.id,
            table.id,
            payload.qq_user_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    seat = await _deliver_table_invitation(
        request,
        table,
        invitation.seat,
        qq_user_id=payload.qq_user_id.strip(),
        initial_password=invitation.provision.initial_password,
        now=platform_now(request),
    )
    return {
        **_seat_payload(request, seat),
        "membership": "unverified",
        "provisioned": invitation.provision.created,
    }


@router.post("/{table_id}/reopen", status_code=status.HTTP_201_CREATED)
async def reopen(table_id: str, request: Request, account: PlatformAccount):
    now = platform_now(request)
    try:
        result = await asyncio.to_thread(
            request.app.state.table_service.reopen,
            account.id,
            table_id,
            now=now,
        )
    except TableError as error:
        _raise_table_http_error(error)
    invitations = []
    for seat in result.seats:
        participant = await asyncio.to_thread(
            request.app.state.account_store.get_by_id,
            seat.player_account_id,
        )
        if participant is None:
            raise HTTPException(status_code=404, detail="not_found")
        delivered = seat
        if result.created or seat.reachable is None:
            delivered = await _deliver_table_invitation(
                request,
                result.table,
                seat,
                qq_user_id=participant.qq_user_id,
                initial_password=None,
                now=now,
            )
        invitations.append(await asyncio.to_thread(_seat_payload, request, delivered))
    return {
        "sourceTableId": result.source_table.id,
        "table": await asyncio.to_thread(_table_payload, request, result.table),
        "invitations": invitations,
    }


@router.post("/{table_id}/decide")
def decide(
    table_id: str,
    payload: DecideRequest,
    request: Request,
    account: PlatformAccount,
):
    _host_table(request, table_id, account.id)
    try:
        result = request.app.state.table_service.decide(
            account.id,
            table_id,
            payload.action,
            deadline_at=payload.deadline_at,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    if isinstance(result, StartResult):
        try:
            request.app.state.table_run_service.begin_run(
                account.id,
                result.table.id,
                now=platform_now(request),
            )
        except TableError as error:
            _raise_table_http_error(error)
        return _start_payload(result)
    return _table_payload(request, result)


@router.post("/{table_id}/start")
def start(table_id: str, request: Request, account: PlatformAccount):
    _host_table(request, table_id, account.id)
    try:
        result = request.app.state.table_service.start(
            account.id,
            table_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    try:
        request.app.state.table_run_service.begin_run(
            account.id,
            result.table.id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _start_payload(result)


@router.post("/{table_id}/suspend")
async def suspend(table_id: str, request: Request, account: PlatformAccount):
    table = _host_table(request, table_id, account.id)
    try:
        result = await asyncio.to_thread(
            request.app.state.table_run_service.suspend,
            account.id,
            table.id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    await _send_table_group_message(request, result.table, result.narrative)
    return {
        "table": _table_payload(request, result.table),
        "runId": result.run_id,
        "narrative": result.narrative,
        "summary": result.summary,
    }


@router.post("/{table_id}/resume")
async def resume(table_id: str, request: Request, account: PlatformAccount):
    table = _host_table(request, table_id, account.id)
    try:
        result = await asyncio.to_thread(
            request.app.state.table_run_service.resume,
            account.id,
            table.id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    await _send_table_group_message(request, result.table, result.narrative)
    return {
        "table": _table_payload(request, result.table),
        "runId": result.run_id,
        "narrative": result.narrative,
        "summary": result.summary,
    }


@router.post("/{table_id}/departures", status_code=status.HTTP_201_CREATED)
async def request_departure(
    table_id: str,
    payload: DepartureRequest,
    request: Request,
    account: PlatformAccount,
):
    table = _host_table(request, table_id, account.id)
    try:
        proposal = await asyncio.to_thread(
            request.app.state.table_departure_service.request_by_host,
            account.id,
            table.id,
            payload.seat_id,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "id": proposal.id,
        "tableId": proposal.table_id,
        "seatId": proposal.seat_id,
        "options": [{"text": option.text, "kind": option.kind} for option in proposal.options],
        "expiresAt": proposal.expires_at.isoformat(),
    }


@router.post("/{table_id}/departures/confirm")
async def confirm_departure(
    table_id: str,
    payload: DepartureConfirmRequest,
    request: Request,
    account: PlatformAccount,
):
    table = _host_table(request, table_id, account.id)
    choice: int | str = (
        payload.selection if payload.selection is not None else payload.custom_text or ""
    )
    try:
        completion = await asyncio.to_thread(
            request.app.state.table_departure_service.confirm,
            account.id,
            table.id,
            selection=choice,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    await _send_table_group_message(request, table, completion.narrative)
    if completion.below_minimum:
        await _send_table_group_message(
            request,
            table,
            TABLE_BELOW_MINIMUM_CONTINUE_MESSAGE,
        )
    return {
        "departureId": completion.departure_id,
        "seatId": completion.seat_id,
        "kind": completion.kind,
        "narrative": completion.narrative,
        "cardNodeId": completion.card_node_id,
        "belowMinimum": completion.below_minimum,
        "playerCount": completion.player_count,
        "minPlayers": completion.min_players,
    }


def _rule_ref_matches(rule_version_ref: str | None, rule_stack: list[str]) -> bool:
    if not rule_stack:
        return rule_version_ref is None
    return rule_version_ref in rule_stack
