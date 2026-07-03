from fastapi import APIRouter, Depends, HTTPException, Request

from trpg_service.api.auth import require_admin_token
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_outbox_item, list_outbox_items

router = APIRouter(
    prefix="/outbox",
    tags=["outbox"],
    dependencies=[Depends(require_admin_token)],
)


def outbox_payload(item) -> dict:
    return {
        "id": item.id,
        "delivery": item.delivery,
        "action": item.action,
        "status": item.status,
        "response": item.response,
        "error": item.error,
    }


@router.get("")
def read_outbox(request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        return {"items": [outbox_payload(item) for item in list_outbox_items(session)]}


@router.get("/{item_id}")
def read_outbox_item(item_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        item = get_outbox_item(session, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="outbox item not found")
        return outbox_payload(item)
