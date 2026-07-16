from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from trpg_service.api.platform_auth import require_platform_account
from trpg_service.records import RecordsError
from trpg_service.storage.models import AccountRecord

router = APIRouter(prefix="/platform/api", tags=["platform-records"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


def _not_found(error: RecordsError) -> None:
    raise HTTPException(status_code=404, detail="not_found") from error


@router.get("/series/{series_id}/home")
def series_home(series_id: str, request: Request, account: PlatformAccount):
    try:
        return request.app.state.records_service.series_home(account.id, series_id)
    except RecordsError as error:
        _not_found(error)


@router.get("/tables/{table_id}/record")
def table_record(table_id: str, request: Request, account: PlatformAccount):
    try:
        return request.app.state.records_service.table_record(account.id, table_id)
    except RecordsError as error:
        _not_found(error)


@router.get("/tables/{table_id}/record/members/{resource_id}")
def table_record_member(
    table_id: str,
    resource_id: str,
    request: Request,
    account: PlatformAccount,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=8_000, ge=1, le=20_000),
):
    try:
        return request.app.state.records_service.read_table_resource(
            account.id,
            table_id,
            resource_id,
            offset=offset,
            limit=limit,
        )
    except RecordsError as error:
        _not_found(error)


@router.get("/me/record")
def personal_record(request: Request, account: PlatformAccount):
    try:
        return request.app.state.records_service.personal_record(account.id)
    except RecordsError as error:
        _not_found(error)


@router.get("/author/scenarios/{scenario_id}/tables")
def author_scenario_tables(
    scenario_id: str,
    request: Request,
    account: PlatformAccount,
):
    try:
        return request.app.state.records_service.author_scenario_tables(
            account.id,
            scenario_id,
        )
    except RecordsError as error:
        _not_found(error)


@router.get("/author/series/{series_id}/cards")
def author_series_cards(
    series_id: str,
    request: Request,
    account: PlatformAccount,
    query: str = Query(default="", max_length=200),
):
    try:
        return request.app.state.records_service.author_series_cards(
            account.id,
            series_id,
            query=query,
        )
    except RecordsError as error:
        _not_found(error)
