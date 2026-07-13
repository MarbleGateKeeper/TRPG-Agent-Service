from datetime import UTC, datetime

from fastapi import HTTPException, Request

from trpg_service.accounts.session_tokens import hash_session_token
from trpg_service.storage.models import AccountRecord

PLATFORM_SESSION_COOKIE = "platform_session"


def platform_now(request: Request) -> datetime:
    clock = getattr(request.app.state, "platform_clock", None)
    return clock() if callable(clock) else datetime.now(UTC)


def secure_platform_cookie(request: Request) -> bool:
    public_base_url = getattr(request.app.state.settings, "public_base_url", "")
    return isinstance(public_base_url, str) and public_base_url.casefold().startswith("https://")


def require_platform_account(request: Request) -> AccountRecord:
    token = request.cookies.get(PLATFORM_SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="unauthorized")
    token_hash = hash_session_token(token)
    now = platform_now(request)
    session = request.app.state.web_session_store.find_active(token_hash, now=now)
    if session is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    account = request.app.state.account_store.get_by_id(session.account_id)
    if account is None:
        request.app.state.web_session_store.revoke(token_hash, now=now)
        raise HTTPException(status_code=401, detail="unauthorized")
    if account.status == "banned":
        request.app.state.web_session_store.revoke(token_hash, now=now)
        raise HTTPException(status_code=401, detail="account_banned")
    request.app.state.web_session_store.touch(token_hash, now=now)
    return account
