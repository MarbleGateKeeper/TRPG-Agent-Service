from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from trpg_service.accounts.service import AccountAuthError, AccountServiceError
from trpg_service.accounts.session_tokens import (
    PLATFORM_SESSION_TTL,
    hash_session_token,
    new_session_token,
)
from trpg_service.api.platform_auth import (
    PLATFORM_SESSION_COOKIE,
    platform_now,
    require_platform_account,
    secure_platform_cookie,
)
from trpg_service.storage.models import AccountRecord

router = APIRouter(prefix="/platform/api/auth", tags=["platform-auth"])
PlatformAccount = Annotated[AccountRecord, Depends(require_platform_account)]


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    current_password: str = Field(alias="currentPassword")
    new_password: str = Field(alias="newPassword")


def _account_summary(account: AccountRecord) -> dict[str, str | bool]:
    return {
        "qqUserId": account.qq_user_id,
        "isAdmin": account.is_admin,
        "canCreate": account.can_create,
        "mustChangePassword": account.must_change_password,
    }


@router.post("/login")
def login(payload: LoginRequest, request: Request):
    now = platform_now(request)
    try:
        account = request.app.state.account_service.authenticate(
            payload.username,
            payload.password,
            now=now,
        )
    except AccountAuthError as exc:
        status_code = 403 if exc.reason == "account_banned" else 401
        raise HTTPException(status_code=status_code, detail=exc.reason) from exc

    token = new_session_token()
    request.app.state.web_session_store.create(
        account_id=account.id,
        token_hash=hash_session_token(token),
        expires_at=now + PLATFORM_SESSION_TTL,
    )
    response = JSONResponse(_account_summary(account))
    response.set_cookie(
        PLATFORM_SESSION_COOKIE,
        token,
        max_age=int(PLATFORM_SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=secure_platform_cookie(request),
        path="/",
    )
    return response


@router.get("/me")
def me(account: PlatformAccount):
    return _account_summary(account)


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    account: PlatformAccount,
):
    try:
        request.app.state.account_service.change_password(
            account.id,
            payload.current_password,
            payload.new_password,
            now=platform_now(request),
        )
    except AccountServiceError as exc:
        raise HTTPException(status_code=400, detail=exc.reason) from exc
    updated = request.app.state.account_store.get_by_id(account.id)
    if updated is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    return _account_summary(updated)


@router.post("/logout")
def logout(request: Request, account: PlatformAccount):
    del account
    token = request.cookies[PLATFORM_SESSION_COOKIE]
    request.app.state.web_session_store.revoke(
        hash_session_token(token),
        now=platform_now(request),
    )
    response = JSONResponse({"ok": True})
    response.delete_cookie(PLATFORM_SESSION_COOKIE, path="/", samesite="lax")
    return response
