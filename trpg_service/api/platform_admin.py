from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.accounts.service import AccountServiceError
from trpg_service.api.auth import require_configured_admin_token
from trpg_service.api.platform_auth import platform_now
from trpg_service.storage.models import AccountRecord, WhitelistedGroupRecord

router = APIRouter(
    prefix="/platform/api/admin",
    tags=["platform-admin"],
    dependencies=[Depends(require_configured_admin_token)],
)


class WhitelistGroupRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    group_id: str = Field(alias="groupId")
    note: str | None = None


class CreateAccountRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    qq_user_id: str = Field(alias="qqUserId")
    is_admin: bool = Field(default=False, alias="isAdmin")
    can_create: bool = Field(default=True, alias="canCreate")


def _whitelist_payload(record: WhitelistedGroupRecord) -> dict[str, str | None]:
    return {"groupId": record.group_id, "note": record.note}


def _account_payload(account: AccountRecord) -> dict[str, str | bool]:
    return {
        "qqUserId": account.qq_user_id,
        "isAdmin": account.is_admin,
        "canCreate": account.can_create,
        "status": account.status,
        "mustChangePassword": account.must_change_password,
    }


@router.post("/whitelist-groups")
def add_whitelist_group(payload: WhitelistGroupRequest, request: Request):
    store = request.app.state.group_whitelist_store
    existing = store.get_by_group_id(payload.group_id)
    if existing is not None:
        return _whitelist_payload(existing)
    return _whitelist_payload(store.add(payload.group_id, note=payload.note))


@router.get("/whitelist-groups")
def list_whitelist_groups(request: Request):
    return {
        "groups": [
            _whitelist_payload(record)
            for record in request.app.state.group_whitelist_store.list_all()
        ]
    }


@router.delete("/whitelist-groups")
def remove_whitelist_group(payload: WhitelistGroupRequest, request: Request):
    return {
        "groupId": payload.group_id,
        "removed": request.app.state.group_whitelist_store.remove(payload.group_id),
    }


@router.post("/accounts")
def create_account(payload: CreateAccountRequest, request: Request):
    result = request.app.state.account_service.provision(
        payload.qq_user_id,
        now=platform_now(request),
        is_admin=payload.is_admin,
        can_create=payload.can_create,
    )
    if not result.created:
        raise HTTPException(status_code=409, detail="account_exists")
    return {
        **_account_payload(result.account),
        "initialPassword": result.initial_password,
    }


@router.get("/accounts")
def list_accounts(request: Request):
    return {
        "accounts": [
            _account_payload(account) for account in request.app.state.account_store.list_all()
        ]
    }


def _updated_account(request: Request, qq_user_id: str) -> AccountRecord:
    account = request.app.state.account_store.get_by_qq_user_id(qq_user_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account_not_found")
    return account


@router.post("/accounts/{qq_user_id}/ban")
def ban_account(qq_user_id: str, request: Request):
    try:
        request.app.state.account_service.ban(qq_user_id, now=platform_now(request))
    except AccountServiceError as exc:
        raise HTTPException(status_code=404, detail=exc.reason) from exc
    return _account_payload(_updated_account(request, qq_user_id))


@router.post("/accounts/{qq_user_id}/unban")
def unban_account(qq_user_id: str, request: Request):
    try:
        request.app.state.account_service.unban(qq_user_id, now=platform_now(request))
    except AccountServiceError as exc:
        raise HTTPException(status_code=404, detail=exc.reason) from exc
    return _account_payload(_updated_account(request, qq_user_id))


@router.post("/accounts/{qq_user_id}/reset-password")
def reset_account_password(qq_user_id: str, request: Request):
    try:
        password = request.app.state.account_service.reset_password(
            qq_user_id,
            now=platform_now(request),
        )
    except AccountServiceError as exc:
        status_code = 403 if exc.reason == "account_banned" else 404
        raise HTTPException(status_code=status_code, detail=exc.reason) from exc
    return {"qqUserId": qq_user_id, "initialPassword": password}
