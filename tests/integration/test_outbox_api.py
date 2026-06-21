from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import create_outbox_item


def make_app(tmp_path: Path):
    return create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))


def test_get_outbox_item_api(tmp_path):
    app = make_app(tmp_path)
    with session_scope(app.state.engine) as session:
        item_id = create_outbox_item(
            session,
            delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
            action={"action": "send_group_msg"},
        ).id
    client = TestClient(app)

    response = client.get(f"/outbox/{item_id}")

    assert response.status_code == 200
    assert response.json()["id"] == item_id
    assert response.json()["status"] == "pending"
    assert response.json()["delivery"]["kind"] == "table-public"
    assert response.json()["action"]["action"] == "send_group_msg"


def test_list_outbox_items_api(tmp_path):
    app = make_app(tmp_path)
    with session_scope(app.state.engine) as session:
        create_outbox_item(
            session,
            delivery=Delivery(kind="table-public", table_id="table_1", text="hello"),
            action={"action": "send_group_msg"},
        )
        create_outbox_item(
            session,
            delivery=Delivery(kind="seat-private", table_id="table_1", seat_key="s1", text="secret"),
            action={"action": "send_private_msg"},
        )
    client = TestClient(app)

    response = client.get("/outbox")

    assert response.status_code == 200
    assert len(response.json()["items"]) == 2
