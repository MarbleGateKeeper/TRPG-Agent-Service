from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.api.platform_auth import platform_now, require_platform_account
from trpg_service.library.service import LibraryError
from trpg_service.library.visibility import viewer_context
from trpg_service.storage.models import AccountRecord, CharacterCardRecord
from trpg_service.tables.service import TableError

router = APIRouter(prefix="/platform/api/cards", tags=["platform-cards"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


class ForkCardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_scenario_version_id: str = Field(
        alias="targetScenarioVersionId",
        min_length=1,
    )
    target_rule_version_ref: str | None = Field(alias="targetRuleVersionRef")
    name: str = Field(min_length=1, max_length=200)
    sheet: dict


class CardMetadataUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=200)
    retired: bool | None = None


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


def _not_found(error: Exception | None = None) -> None:
    if error is None:
        raise HTTPException(status_code=404, detail="not_found")
    raise HTTPException(status_code=404, detail="not_found") from error


def _valid_rule_target(rule_version_ref: str | None, rule_stack: list[str]) -> bool:
    if not rule_stack:
        return rule_version_ref is None
    return rule_version_ref in rule_stack


@router.get("")
def list_cards(request: Request, account: PlatformAccount):
    return {
        "cards": [
            _card_payload(card)
            for card in request.app.state.character_card_store.list_by_owner(account.id)
        ]
    }


@router.get("/{card_id}")
def card_detail(card_id: str, request: Request, account: PlatformAccount):
    card = request.app.state.character_card_store.get(card_id)
    if card is None or card.owner_account_id != account.id:
        _not_found()
    nodes = request.app.state.card_node_store.tree_for_card(card.id)
    child_ids_by_parent: dict[str, list[str]] = {}
    for node in nodes:
        if node.parent_id is not None:
            child_ids_by_parent.setdefault(node.parent_id, []).append(node.id)
    return {
        "card": _card_payload(card),
        "experienceChapters": card.experience_chapters,
        "nodes": [
            {
                "id": node.id,
                "cardId": node.card_id,
                "parentId": node.parent_id,
                "kind": node.kind,
                "sheet": node.sheet,
                "ruleVersionRef": node.rule_version_ref,
                "scenarioVersionId": node.scenario_version_id,
                "sourceTableId": node.source_table_id,
                "experience": node.experience,
                "childIds": child_ids_by_parent.get(node.id, []),
            }
            for node in nodes
        ],
    }


@router.patch("/{card_id}")
def update_card_metadata(
    card_id: str,
    payload: CardMetadataUpdateRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        card = request.app.state.character_card_store.update_metadata(
            card_id,
            owner_account_id=account.id,
            name=payload.name,
            retired=payload.retired,
            now=platform_now(request),
        )
    except ValueError as error:
        if str(error) == "card_owner_mismatch":
            _not_found(error)
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"card": _card_payload(card)}


@router.post("/{source_card_id}/fork", status_code=status.HTTP_201_CREATED)
def fork_card(
    source_card_id: str,
    payload: ForkCardRequest,
    request: Request,
    account: PlatformAccount,
):
    source = request.app.state.character_card_store.get(source_card_id)
    if source is None or source.owner_account_id != account.id:
        _not_found()

    version = request.app.state.scenario_store.get_version(
        payload.target_scenario_version_id
    )
    if version is None:
        _not_found()
    try:
        scenario = request.app.state.library_service.get_visible_scenario(
            viewer_context(account, ()),
            version.scenario_id,
        )
    except LibraryError as error:
        _not_found(error)

    if not _valid_rule_target(payload.target_rule_version_ref, version.rule_stack):
        raise HTTPException(status_code=400, detail="card_fork_target_invalid")

    try:
        card = request.app.state.card_service.fork_card(
            account.id,
            source_card_id,
            series_id=scenario.series_id,
            rule_version_ref=payload.target_rule_version_ref,
            name=payload.name,
            sheet=payload.sheet,
            now=platform_now(request),
            source_scenario_version_id=version.id,
        )
    except TableError as error:
        if error.reason == "card_not_usable":
            _not_found(error)
        raise HTTPException(status_code=400, detail=error.reason) from error
    return {"card": _card_payload(card), "forkedFrom": card.forked_from}
