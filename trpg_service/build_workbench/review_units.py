from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

from trpg_service.build_workbench.document_adapters import adapter_for_product
from trpg_service.build_workbench.workspace_view import latest_product_drafts
from trpg_service.stage_sessions.workspace_state import build_workbench

_CONFIRMED_EVENT_KINDS = {"accepted", "applied-author-edit"}
_DECISION_EVENT_KINDS = _CONFIRMED_EVENT_KINDS | {"rejected"}


class ReviewConflict(ValueError):
    pass


class ReviewLedger:
    def __init__(self, workspace: dict):
        self.workspace = workspace if isinstance(workspace, dict) else {}

    def units(self, product_type: str | None = None) -> list[dict]:
        definitions = self._definitions()
        return [
            self._effective_unit(definition)
            for definition in definitions
            if product_type is None or definition["productType"] == product_type
        ]

    def unit(self, unit_id: str) -> dict | None:
        return next((unit for unit in self.units() if unit["id"] == unit_id), None)

    def decide(
        self,
        unit_id,
        decision,
        expected_hash,
        idempotency_key,
        user_id,
        note=None,
    ) -> dict:
        if decision not in {"accepted", "rejected"}:
            raise ValueError("invalid_review_decision")
        unit = self.unit(unit_id)
        if unit is None:
            raise ValueError("review_unit_not_found")
        if unit["currentContentHash"] != expected_hash:
            raise ReviewConflict("source_changed")
        key = _required_text(idempotency_key, "invalid_idempotency_key")
        replay = self._idempotent_result(key, unit_id, decision, expected_hash)
        if replay is not None:
            return replay

        timestamp = _now()
        event_id = f"review_evt_{uuid4().hex}"
        events = self._events(create=True)
        events.extend(
            [
                {
                    "kind": "shown",
                    "reviewUnitId": unit_id,
                    "contentHash": expected_hash,
                    "eventId": f"{event_id}_shown",
                    "userId": user_id,
                    "createdAt": timestamp,
                    "idempotencyKey": key,
                },
                {
                    "kind": decision,
                    "reviewUnitId": unit_id,
                    "contentHash": expected_hash,
                    "eventId": event_id,
                    "userId": user_id,
                    "createdAt": timestamp,
                    "idempotencyKey": key,
                    **({"note": note} if note is not None else {}),
                },
            ]
        )
        return {"ok": True, "reviewUnit": self.unit(unit_id)}

    def record_shown(
        self,
        unit_id,
        expected_hash,
        user_id,
        *,
        event_id: str | None = None,
    ) -> dict:
        unit = self._current_unit(unit_id, expected_hash)
        identifier = event_id or f"review_evt_{uuid4().hex}"
        if not any(event.get("eventId") == identifier for event in self._events()):
            self._events(create=True).append(
                {
                    "kind": "shown",
                    "reviewUnitId": unit_id,
                    "contentHash": expected_hash,
                    "eventId": identifier,
                    "userId": user_id,
                    "createdAt": _now(),
                }
            )
        return {"ok": True, "reviewUnit": self.unit(unit["id"])}

    def record_applied_author_edit(
        self,
        unit_id,
        expected_hash,
        user_id,
        *,
        event_id: str | None = None,
        note: str | None = None,
    ) -> dict:
        unit = self._current_unit(unit_id, expected_hash)
        identifier = event_id or f"review_evt_{uuid4().hex}"
        if not any(event.get("eventId") == identifier for event in self._events()):
            self._events(create=True).append(
                {
                    "kind": "applied-author-edit",
                    "reviewUnitId": unit_id,
                    "contentHash": expected_hash,
                    "eventId": identifier,
                    "userId": user_id,
                    "createdAt": _now(),
                    **({"note": note} if note is not None else {}),
                }
            )
        return {"ok": True, "reviewUnit": self.unit(unit["id"])}

    def counts(self) -> dict[str, int]:
        counts = {
            "unshown": 0,
            "pending": 0,
            "confirmed": 0,
            "stale": 0,
            "rejected": 0,
        }
        for unit in self.units():
            counts[unit["effectiveStatus"]] += 1
        return counts

    def required_status(self, product_type: str) -> dict:
        units = [
            unit
            for unit in self.units(product_type)
            if unit["blockingLevel"] == "required"
        ]
        blockers: list[dict] = []
        confirmed = 0
        for unit in units:
            status = unit["effectiveStatus"]
            if status == "confirmed":
                confirmed += 1
                continue
            reason = {
                "unshown": "unshown_required_review_unit",
                "pending": "unconfirmed_required_review_unit",
                "stale": "stale_review_unit",
                "rejected": "rejected_review_unit",
            }[status]
            blockers.append(
                {
                    "reason": reason,
                    "reviewUnitId": unit["id"],
                    "productType": unit["productType"],
                    "title": unit["title"],
                    "nodeId": unit.get("nodeId"),
                    "purpose": unit["purpose"],
                    "status": status,
                }
            )
        return {
            "blockers": blockers,
            "requiredReviewUnits": len(units),
            "confirmedReviewUnits": confirmed,
        }

    def _definitions(self) -> list[dict]:
        definitions: list[dict] = []
        for product_type, draft in latest_product_drafts(self.workspace).items():
            adapter = adapter_for_product(product_type)
            definitions.extend(
                adapter.review_definitions(
                    draft.get("content"),
                    source_key=f"{product_type}:active-draft",
                    revision={
                        "sourceRecordId": draft.get("id"),
                        "draftVersion": _version(draft),
                    },
                )
            )
        return definitions

    def _effective_unit(self, definition: dict) -> dict:
        history = [
            deepcopy(event)
            for event in self._events()
            if event.get("reviewUnitId") == definition["id"]
        ]
        current_hash = definition["currentContentHash"]
        current_events = [
            event for event in history if event.get("contentHash") == current_hash
        ]
        current_decisions = [
            event
            for event in current_events
            if event.get("kind") in _DECISION_EVENT_KINDS
        ]
        if current_decisions:
            latest_kind = current_decisions[-1]["kind"]
            status = "confirmed" if latest_kind in _CONFIRMED_EVENT_KINDS else "rejected"
        elif any(event.get("kind") == "shown" for event in current_events):
            status = "pending"
        elif any(
            event.get("kind") in _CONFIRMED_EVENT_KINDS
            and event.get("contentHash") != current_hash
            for event in history
        ):
            status = "stale"
        else:
            status = "unshown"
        return {**deepcopy(definition), "effectiveStatus": status, "history": history}

    def _events(self, *, create: bool = False) -> list[dict]:
        workbench = build_workbench(self.workspace) if create else self.workspace.get(
            "buildWorkbench"
        )
        if not isinstance(workbench, dict):
            return []
        events = workbench.get("reviewEvents")
        if isinstance(events, list):
            return [event for event in events if isinstance(event, dict)] if not create else events
        if create:
            workbench["reviewEvents"] = []
            return workbench["reviewEvents"]
        return []

    def _current_unit(self, unit_id, expected_hash) -> dict:
        unit = self.unit(unit_id)
        if unit is None:
            raise ValueError("review_unit_not_found")
        if unit["currentContentHash"] != expected_hash:
            raise ReviewConflict("source_changed")
        return unit

    def _idempotent_result(
        self,
        key: str,
        unit_id: str,
        decision: str,
        expected_hash: str,
    ) -> dict | None:
        keyed = [
            event for event in self._events() if event.get("idempotencyKey") == key
        ]
        if not keyed:
            return None
        decisions = [event for event in keyed if event.get("kind") in _DECISION_EVENT_KINDS]
        if (
            len(decisions) == 1
            and decisions[0].get("reviewUnitId") == unit_id
            and decisions[0].get("kind") == decision
            and decisions[0].get("contentHash") == expected_hash
        ):
            return {"ok": True, "reviewUnit": self.unit(unit_id)}
        raise ReviewConflict("idempotency_conflict")


def _version(draft: dict) -> int:
    value = draft.get("version", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return 0


def _required_text(value, reason: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(reason)
    return value.strip()


def _now() -> str:
    return datetime.now(UTC).isoformat()
