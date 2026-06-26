from __future__ import annotations

from dataclasses import dataclass
import re

from trpg_service.adapters.napcat.onebot_api import onebot_action


@dataclass
class RunCommandController:
    seats: object
    seat_binding_store: object | None
    private_contexts_by_user: dict
    provider: object
    batcher: object
    outbox: object

    def join(self, event, context) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        seat_key = (
            self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
            if self.seat_binding_store is not None
            else None
        )
        seat = (
            self.seats.bind(context.table_id, event.user_id, seat_key)
            if seat_key is not None
            else self.seats.join(context.table_id, event.user_id)
        )
        self.private_contexts_by_user[event.user_id] = context
        if self.seat_binding_store is not None:
            self.seat_binding_store.bind(
                group_id=event.group_id,
                table_id=context.table_id,
                run_id=context.run_id,
                user_id=event.user_id,
                seat_key=seat.seat_key,
            )
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": f"�Ѱ󶨵���λ {seat.seat_key}",
                },
            )
        ]

    def leave(self, event, context) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        seat = self.seats.binding_for_user(context.table_id, event.user_id)
        seat_key = seat.seat_key if seat is not None else None
        if seat_key is None and self.seat_binding_store is not None:
            seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
        if seat_key is None:
            return _group_message(event.group_id, "��ǰû�а���λ��")
        self.seats.leave(context.table_id, event.user_id)
        self.private_contexts_by_user.pop(event.user_id, None)
        if self.seat_binding_store is not None:
            self.seat_binding_store.leave(
                table_id=context.table_id,
                run_id=context.run_id,
                user_id=event.user_id,
            )
        return _group_message(event.group_id, f"���뿪��λ {seat_key}")

    def swap(self, event, context, text: str) -> list[dict]:
        if event.user_id is None or event.group_id is None:
            return []
        to_user_id = mentioned_user_id_from_text(text)
        if to_user_id is None:
            return _group_message(event.group_id, "��ʹ�� /swap @Ҫ������λ����")
        if to_user_id == event.user_id:
            return _group_message(event.group_id, "Ŀ���û��Ѿ��ǵ�ǰ��λ�����ˡ�")
        target_seat = self.seats.binding_for_user(context.table_id, to_user_id)
        if target_seat is None and self.seat_binding_store is not None:
            target_seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                to_user_id,
            )
            if target_seat_key is not None:
                target_seat = self.seats.bind(context.table_id, to_user_id, target_seat_key)
        if target_seat is not None:
            return _group_message(
                event.group_id,
                f"Ŀ���û��Ѿ�������λ {target_seat.seat_key}��",
            )
        seat = self.seats.binding_for_user(context.table_id, event.user_id)
        if seat is None and self.seat_binding_store is not None:
            stored_seat_key = self.seat_binding_store.seat_key_for_run_user(
                context.table_id,
                context.run_id,
                event.user_id,
            )
            if stored_seat_key is not None:
                seat = self.seats.bind(context.table_id, event.user_id, stored_seat_key)
        if seat is None:
            return _group_message(event.group_id, "��ǰû�п�ת������λ��")
        seat = self.seats.swap(context.table_id, event.user_id, to_user_id)
        self.private_contexts_by_user.pop(event.user_id, None)
        self.private_contexts_by_user[to_user_id] = context
        if self.seat_binding_store is not None:
            self.seat_binding_store.swap(
                group_id=event.group_id,
                table_id=context.table_id,
                run_id=context.run_id,
                from_user_id=event.user_id,
                to_user_id=to_user_id,
                seat_key=seat.seat_key,
            )
        return _group_message(event.group_id, f"�ѽ���λ {seat.seat_key} ת���� {to_user_id}")

    def status(self, event, context) -> list[dict]:
        if event.group_id is None:
            return []
        open_batch = self.batcher.open_batches.get(context.run_id)
        open_batch_message_count = len(open_batch.message_ids) if open_batch is not None else 0
        provider_name = provider_status_name(self.provider)
        message = "\n".join(
            [
                "TRPG Service Status",
                f"table={context.table_id}",
                f"run={context.run_id}",
                f"seats={len(self.seats.seats.get(context.table_id, []))}",
                f"openBatchMessages={open_batch_message_count}",
                f"provider={provider_name}",
                f"outbox={type(self.outbox).__name__}",
            ]
        )
        return [
            onebot_action(
                "send_group_msg",
                {
                    "group_id": int(event.group_id),
                    "message": message,
                },
            )
        ]


def mentioned_user_id_from_text(text: str) -> str | None:
    match = re.search(r"\[at:([0-9]+)\]", text)
    if match:
        return match.group(1)
    match = re.search(r"@([0-9]+)", text)
    if match:
        return match.group(1)
    return None


def provider_status_name(provider: object) -> str:
    seen: set[int] = set()
    current = provider
    while id(current) not in seen:
        seen.add(id(current))
        for attr in ("inner", "default_provider"):
            child = getattr(current, attr, None)
            if child is not None:
                current = child
                break
        else:
            return type(current).__name__
    return type(provider).__name__


def _group_message(group_id: str, message: str) -> list[dict]:
    return [
        onebot_action(
            "send_group_msg",
            {
                "group_id": int(group_id),
                "message": message,
            },
        )
    ]
