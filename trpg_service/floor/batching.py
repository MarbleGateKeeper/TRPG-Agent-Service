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
