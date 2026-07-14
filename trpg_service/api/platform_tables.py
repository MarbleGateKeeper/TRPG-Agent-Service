from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.adapters.napcat.onebot_api import onebot_action
from trpg_service.api.platform_auth import platform_now, require_platform_account
from trpg_service.storage.models import (
    AccountRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
)
from trpg_service.tables.service import StartResult, TableError
from trpg_service.texts import (
    table_invite_fallback_message,
    table_invite_private_message,
)

router = APIRouter(prefix="/platform/api/tables", tags=["platform-tables"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


class RespondRequest(BaseModel):
    accept: bool


class CreateCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=200)
    sheet: dict
    rule_version_ref: str | None = Field(default=None, alias="ruleVersionRef")


class AssignCardRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    card_id: str = Field(alias="cardId", min_length=1)


class ReadyRequest(BaseModel):
    ready: bool


class FitnessOverrideRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seat_id: str = Field(alias="seatId", min_length=1)


class ConfigRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    deadline_at: datetime | None = Field(default=None, alias="deadlineAt")
    canon_node_id: str | None = Field(default=None, alias="canonNodeId")
    host_plays: bool | None = Field(default=None, alias="hostPlays")


class InviteRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    qq_user_id: str = Field(alias="qqUserId", min_length=1, max_length=64, pattern=r"^\d+$")


class DecideRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    action: Literal["extend", "start_without_unready", "cancel"]
    deadline_at: datetime | None = Field(default=None, alias="deadlineAt")


def _raise_table_http_error(error: TableError) -> None:
    if error.reason == "not_found":
        raise HTTPException(status_code=404, detail="not_found") from error
    if error.reason == "card_unfit":
        issues = error.details.get("issues")
        safe_issues = (
            list(issues)
            if isinstance(issues, list) and all(isinstance(issue, str) for issue in issues)
            else []
        )
        raise HTTPException(
            status_code=400,
            detail={"reason": "card_unfit", "issues": safe_issues},
        ) from error
    if error.reason in {"group_active_table_conflict", "table_not_ready"}:
        raise HTTPException(status_code=409, detail=error.reason) from error
    raise HTTPException(status_code=400, detail=error.reason) from error


def _table_payload(request: Request, table: PlayTableRecord) -> dict:
    scenario = request.app.state.table_service._scenario_for_table(table)
    version = request.app.state.table_service.scenario_version_for_table(table)
    return {
        "id": table.id,
        "groupId": table.group_id,
        "scenarioId": scenario.id,
        "scenarioName": scenario.name,
        "scenarioVersionId": table.scenario_version_id,
        "ruleStack": version.rule_stack,
        "canonNodeId": table.canon_node_id,
        "hostAccountId": table.host_account_id,
        "hostPlays": table.host_plays,
        "status": table.status,
        "deadlineAt": table.deadline_at.isoformat(),
        "hardDeadlineAt": table.hard_deadline_at.isoformat(),
        "halfwayRemindedAt": _iso(table.halfway_reminded_at),
        "finalRemindedAt": _iso(table.final_reminded_at),
        "decisionRequestedAt": _iso(table.decision_requested_at),
    }


def _seat_payload(request: Request, seat: PlayTableSeatRecord) -> dict:
    account = request.app.state.account_store.get_by_id(seat.player_account_id)
    card = (
        request.app.state.character_card_store.get(seat.card_id)
        if seat.card_id is not None
        else None
    )
    return {
        "id": seat.id,
        "playerAccountId": seat.player_account_id,
        "qqUserId": account.qq_user_id if account is not None else None,
        "inviteStatus": seat.invite_status,
        "reachable": seat.reachable,
        "cardId": seat.card_id,
        "cardName": card.name if card is not None else None,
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


@router.get("/mine")
def mine(request: Request, account: PlatformAccount):
    invitations = []
    for seat in request.app.state.play_table_seat_store.list_by_player(account.id):
        if seat.invite_status == "removed":
            continue
        table = request.app.state.play_table_store.get(seat.table_id)
        if table is not None:
            invitations.append({**_table_payload(request, table), "seat": _seat_payload(request, seat)})
    return {
        "invitations": invitations,
        "hostedTables": [
            _table_payload(request, table)
            for table in request.app.state.play_table_store.list_by_host(account.id)
        ],
    }


@router.post("/{table_id}/respond")
def respond(table_id: str, payload: RespondRequest, request: Request, account: PlatformAccount):
    _participant_seat(request, table_id, account.id)
    try:
        seat = request.app.state.table_service.respond(
            account.id,
            table_id,
            accept=payload.accept,
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.get("/{table_id}/preparation")
def preparation(table_id: str, request: Request, account: PlatformAccount):
    table, seat = _participant_seat(request, table_id, account.id)
    try:
        cards = request.app.state.card_service.usable_cards(account.id, table.id)
    except TableError as error:
        _raise_table_http_error(error)
    return {
        "table": _table_payload(request, table),
        "seat": _seat_payload(request, seat),
        "usableCards": [_card_payload(card) for card in cards],
    }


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
    scenario = request.app.state.table_service._scenario_for_table(table)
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
            now=platform_now(request),
        )
    except TableError as error:
        _raise_table_http_error(error)
    return _seat_payload(request, seat)


@router.get("/{table_id}/console")
def console(table_id: str, request: Request, account: PlatformAccount):
    table = _host_table(request, table_id, account.id)
    return {
        "table": _table_payload(request, table),
        "seats": [
            _seat_payload(request, seat)
            for seat in request.app.state.play_table_seat_store.seats_for(table.id)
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
        scenario = request.app.state.table_service._scenario_for_table(table)
    except TableError as error:
        _raise_table_http_error(error)
    message = table_invite_private_message(
        table_id=table.id,
        scenario_name=scenario.name,
        url=f"{request.app.state.settings.public_base_url.rstrip('/')}/platform/tables/{table.id}",
        qq_user_id=payload.qq_user_id.strip(),
        initial_password=invitation.provision.initial_password,
    )
    result = await request.app.state.napcat_dispatcher.send_action(
        onebot_action(
            "send_private_msg",
            {"user_id": int(payload.qq_user_id), "message": message},
        )
    )
    reachable = bool(getattr(result, "ok", False))
    seat = request.app.state.play_table_seat_store.set_reachable(
        invitation.seat.id,
        reachable,
        now=platform_now(request),
    )
    if not reachable:
        await request.app.state.napcat_dispatcher.send_action(
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(table.group_id),
                    "message": table_invite_fallback_message(payload.qq_user_id.strip()),
                },
            )
        )
    return {
        **_seat_payload(request, seat),
        "membership": "unverified",
        "provisioned": invitation.provision.created,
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
    return _start_payload(result)


def _rule_ref_matches(rule_version_ref: str | None, rule_stack: list[str]) -> bool:
    if not rule_stack:
        return rule_version_ref is None
    return rule_version_ref in rule_stack
