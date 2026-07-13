import hashlib
import hmac
import secrets

_ALPHABET = "abcdefghjkmnpqrstuvwxyzACDEFHJKLMNPQRSTUVWXYZ2345679"
INITIAL_PASSWORD_LENGTH = 12
MIN_PASSWORD_LENGTH = 10


def generate_initial_password() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(INITIAL_PASSWORD_LENGTH))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
    )
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=2**14,
            r=8,
            p=1,
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (TypeError, ValueError):
        return False
