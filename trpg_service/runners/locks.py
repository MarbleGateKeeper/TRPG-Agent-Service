from collections.abc import Iterator
from contextlib import contextmanager


class RunAlreadyLockedError(RuntimeError):
    pass


class RunLockRegistry:
    def __init__(self):
        self.locked_run_ids: set[str] = set()

    @contextmanager
    def acquire(self, run_id: str) -> Iterator[None]:
        if run_id in self.locked_run_ids:
            raise RunAlreadyLockedError(f"run is already locked: {run_id}")
        self.locked_run_ids.add(run_id)
        try:
            yield
        finally:
            self.locked_run_ids.remove(run_id)
