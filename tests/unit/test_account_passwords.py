import hashlib

from trpg_service.accounts.passwords import (
    INITIAL_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    generate_initial_password,
    hash_password,
    verify_password,
)
from trpg_service.accounts.session_tokens import hash_session_token, new_session_token

UNAMBIGUOUS_ALPHABET = frozenset(
    "abcdefghjkmnpqrstuvwxyzACDEFHJKLMNPQRSTUVWXYZ2345679"
)


def test_password_hash_round_trip_and_wrong_password_rejection():
    stored = hash_password("correct horse battery staple")

    assert verify_password("correct horse battery staple", stored) is True
    assert verify_password("wrong password", stored) is False


def test_password_hash_uses_a_fresh_salt_each_time():
    first = hash_password("same-password")
    second = hash_password("same-password")

    assert first != second
    assert verify_password("same-password", first) is True
    assert verify_password("same-password", second) is True


def test_password_verification_rejects_malformed_or_unknown_hashes():
    assert verify_password("anything", "") is False
    assert verify_password("anything", "argon2$salt$digest") is False
    assert verify_password("anything", "scrypt$not-hex$also-not-hex") is False


def test_initial_password_is_twelve_unambiguous_characters():
    generated = {generate_initial_password() for _ in range(20)}

    assert INITIAL_PASSWORD_LENGTH == 12
    assert MIN_PASSWORD_LENGTH == 10
    assert all(len(password) == INITIAL_PASSWORD_LENGTH for password in generated)
    assert all(set(password) <= UNAMBIGUOUS_ALPHABET for password in generated)
    assert len(generated) > 1


def test_session_token_has_platform_prefix_and_sha256_hash():
    token = new_session_token()

    assert token.startswith("pt_")
    assert len(token) > len("pt_")
    assert hash_session_token(token) == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert hash_session_token(token) == hash_session_token(token)
