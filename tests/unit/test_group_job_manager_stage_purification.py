from dataclasses import fields
from importlib.util import find_spec

from trpg_service.floor.runtime import FloorRuntime


def test_floor_runtime_no_longer_accepts_legacy_group_job_scaffold():
    field_names = {field.name for field in fields(FloorRuntime)}

    assert "group_job_manager" not in field_names
    assert "group_run_starter" not in field_names


def test_legacy_group_scaffold_modules_are_removed():
    assert find_spec("trpg_service.storage.group_job_manager") is None
    assert find_spec("trpg_service.storage.group_run_starter") is None
    assert find_spec("trpg_service.runners.build_world") is None
