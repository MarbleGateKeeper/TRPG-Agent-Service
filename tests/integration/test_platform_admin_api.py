from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.accounts.passwords import verify_password
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _client(tmp_path: Path, *, admin_api_token: str) -> TestClient:
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-admin.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            admin_api_token=admin_api_token,
        )
    )
    app.state.platform_clock = lambda: NOW
    return TestClient(app)


def _headers(token: str = "secret-admin") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_admin_router_rejects_every_endpoint_when_token_is_not_configured(tmp_path):
    client = _client(tmp_path, admin_api_token="")
    requests = (
        ("get", "/platform/api/admin/whitelist-groups", None),
        ("post", "/platform/api/admin/whitelist-groups", {"groupId": "20001"}),
        ("delete", "/platform/api/admin/whitelist-groups", {"groupId": "20001"}),
        ("get", "/platform/api/admin/accounts", None),
        ("post", "/platform/api/admin/accounts", {"qqUserId": "10001"}),
        ("post", "/platform/api/admin/accounts/10001/ban", None),
        ("post", "/platform/api/admin/accounts/10001/unban", None),
        ("post", "/platform/api/admin/accounts/10001/reset-password", None),
    )

    for method, path, payload in requests:
        response = client.request(method, path, json=payload)
        assert response.status_code == 403
        assert response.json() == {"detail": "admin_token_not_configured"}


def test_admin_router_requires_matching_bearer_token(tmp_path):
    client = _client(tmp_path, admin_api_token="secret-admin")

    assert client.get("/platform/api/admin/accounts").status_code == 401
    assert client.get(
        "/platform/api/admin/accounts",
        headers=_headers("wrong"),
    ).status_code == 401
    assert client.get(
        "/platform/api/admin/accounts",
        headers=_headers(),
    ).status_code == 200


def test_admin_manages_group_whitelist_idempotently(tmp_path):
    client = _client(tmp_path, admin_api_token="secret-admin")

    first = client.post(
        "/platform/api/admin/whitelist-groups",
        headers=_headers(),
        json={"groupId": "20001", "note": "campaign group"},
    )
    duplicate = client.post(
        "/platform/api/admin/whitelist-groups",
        headers=_headers(),
        json={"groupId": "20001", "note": "ignored duplicate"},
    )

    assert first.status_code == 200
    assert duplicate.status_code == 200
    assert duplicate.json() == first.json()
    assert client.get(
        "/platform/api/admin/whitelist-groups",
        headers=_headers(),
    ).json() == {
        "groups": [{"groupId": "20001", "note": "campaign group"}]
    }

    removed = client.request(
        "DELETE",
        "/platform/api/admin/whitelist-groups",
        headers=_headers(),
        json={"groupId": "20001"},
    )
    assert removed.status_code == 200
    assert removed.json() == {"groupId": "20001", "removed": True}
    assert client.app.state.group_whitelist_store.is_whitelisted("20001") is False


def test_admin_creates_account_once_and_lists_without_password_fields(tmp_path):
    client = _client(tmp_path, admin_api_token="secret-admin")

    response = client.post(
        "/platform/api/admin/accounts",
        headers=_headers(),
        json={"qqUserId": "10001", "isAdmin": True, "canCreate": False},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["qqUserId"] == "10001"
    assert payload["isAdmin"] is True
    assert payload["canCreate"] is False
    assert len(payload["initialPassword"]) == 12
    record = client.app.state.account_store.get_by_qq_user_id("10001")
    assert verify_password(payload["initialPassword"], record.password_hash) is True

    duplicate = client.post(
        "/platform/api/admin/accounts",
        headers=_headers(),
        json={"qqUserId": "10001"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "account_exists"}

    listed = client.get("/platform/api/admin/accounts", headers=_headers())
    assert listed.status_code == 200
    listed_payload = listed.json()
    assert listed_payload == {
        "accounts": [
            {
                "qqUserId": "10001",
                "isAdmin": True,
                "canCreate": False,
                "status": "active",
                "mustChangePassword": True,
            }
        ]
    }
    listed_keys = set(listed_payload["accounts"][0])
    assert {"password", "passwordHash", "initialPassword"}.isdisjoint(listed_keys)


def test_admin_bans_unbans_and_resets_password(tmp_path):
    client = _client(tmp_path, admin_api_token="secret-admin")
    created = client.post(
        "/platform/api/admin/accounts",
        headers=_headers(),
        json={"qqUserId": "10001"},
    ).json()

    banned = client.post(
        "/platform/api/admin/accounts/10001/ban",
        headers=_headers(),
    )
    assert banned.status_code == 200
    assert banned.json()["status"] == "banned"
    assert client.app.state.account_store.get_by_qq_user_id("10001").status == "banned"

    unbanned = client.post(
        "/platform/api/admin/accounts/10001/unban",
        headers=_headers(),
    )
    assert unbanned.status_code == 200
    assert unbanned.json()["status"] == "active"

    reset = client.post(
        "/platform/api/admin/accounts/10001/reset-password",
        headers=_headers(),
    )
    assert reset.status_code == 200
    assert reset.json()["qqUserId"] == "10001"
    assert reset.json()["initialPassword"] != created["initialPassword"]
    record = client.app.state.account_store.get_by_qq_user_id("10001")
    assert verify_password(reset.json()["initialPassword"], record.password_hash) is True
    assert record.must_change_password is True
