import hmac

from fastapi import HTTPException, Request


def require_admin_token(request: Request) -> None:
    expected = request.app.state.settings.admin_api_token
    if not expected:
        return
    authorization = request.headers.get("authorization", "")
    if not hmac.compare_digest(authorization, f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="unauthorized")


def require_configured_admin_token(request: Request) -> None:
    expected = request.app.state.settings.admin_api_token
    if not expected:
        raise HTTPException(status_code=403, detail="admin_token_not_configured")
    require_admin_token(request)
