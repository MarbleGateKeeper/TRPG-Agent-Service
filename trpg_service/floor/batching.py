from dataclasses import dataclass, field
from uuid import uuid4


@dataclass
class BatchState:
    id: str
    run_id: str
    trigger: str | None = None
    status: str = "open"
    message_ids: list[str] = field(default_factory=list)


class TurnBatcher:
    def __init__(self):
        self.open_batches: dict[str, BatchState] = {}

    def add_message(self, run_id: str, message_id: str) -> BatchState:
        batch = self.open_batches.get(run_id)
        if batch is None:
            batch = BatchState(id=f"batch_{uuid4().hex}", run_id=run_id)
            self.open_batches[run_id] = batch
        batch.message_ids.append(message_id)
        return batch

    def settle(self, run_id: str, trigger: str) -> BatchState:
        batch = self.open_batches.pop(run_id, None)
        if batch is None:
            batch = BatchState(id=f"batch_{uuid4().hex}", run_id=run_id)
        batch.trigger = trigger
        batch.status = "submitted"
        return batch

    def reopen(self, batch: BatchState) -> None:
        if not batch.message_ids:
            return
        batch.trigger = None
        batch.status = "open"
        existing = self.open_batches.get(batch.run_id)
        if existing is None:
            self.open_batches[batch.run_id] = batch
            return
        existing_ids = set(existing.message_ids)
        for message_id in batch.message_ids:
            if message_id not in existing_ids:
                existing.message_ids.append(message_id)
