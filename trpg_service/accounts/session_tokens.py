import hashlib
import secrets
from datetime import timedelta

PLATFORM_SESSION_TTL = timedelta(days=30)


def new_session_token() -> str:
    return f"pt_{secrets.token_urlsafe(32)}"


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
