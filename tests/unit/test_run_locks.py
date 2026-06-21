import pytest

from trpg_service.runners.locks import RunAlreadyLockedError, RunLockRegistry


def test_run_lock_rejects_second_acquire_for_same_run():
    registry = RunLockRegistry()

    with registry.acquire("run_1"):
        with pytest.raises(RunAlreadyLockedError, match="run is already locked"):
            with registry.acquire("run_1"):
                pass


def test_run_lock_allows_different_runs_and_releases_after_context():
    registry = RunLockRegistry()

    with registry.acquire("run_1"):
        with registry.acquire("run_2"):
            assert registry.locked_run_ids == {"run_1", "run_2"}

    assert registry.locked_run_ids == set()
    with registry.acquire("run_1"):
        assert registry.locked_run_ids == {"run_1"}
