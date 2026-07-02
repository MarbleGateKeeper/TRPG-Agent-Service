import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from trpg_service.smoke.napcat_flow import _read_run_prompt_diagnostics
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def _register_artifact(tmp_path, package_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'service.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(package_path),
                sha256="0" * 64,
                size_bytes=package_path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="not-bundle",
                bundle_manifest=None,
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id
    return SimpleNamespace(state=SimpleNamespace(engine=engine)), artifact_id


def _write_diagnostics_package(path, diagnostics):
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "audit/runtime-context-diagnostics.json",
            json.dumps(diagnostics),
        )
    return path


def _write_invalid_utf8_package(path):
    with ZipFile(path, "w") as archive:
        archive.writestr("audit/runtime-context-diagnostics.json", b"\xff\xfe\x80")
    return path


def _valid_diagnostics(**overrides):
    diagnostics = {
        "prompt_token_totals": [{"call": "primary", "estimated": 100}],
        "budget": {"max_prompt_tokens": 12000},
        "repair_pass_count": 0,
    }
    for key, value in overrides.items():
        if value is _MISSING:
            diagnostics.pop(key, None)
        else:
            diagnostics[key] = value
    return diagnostics


_MISSING = object()


@pytest.mark.parametrize("root", [[], None])
def test_read_run_prompt_diagnostics_returns_defaults_when_json_root_is_not_object(
    tmp_path,
    root,
):
    package_path = _write_diagnostics_package(tmp_path / "run-state.zip", root)
    app, artifact_id = _register_artifact(tmp_path, package_path)

    diagnostics = _read_run_prompt_diagnostics(app, artifact_id)

    assert diagnostics["available"] is False
    assert diagnostics["budgeted"] is False
    assert diagnostics["primaryEstimated"] is None
    assert diagnostics["maxPromptTokens"] is None
    assert diagnostics["repairPassCount"] is None
    assert diagnostics["calls"] == []


@pytest.mark.parametrize("package_kind", ["invalid-utf8", "bad-zip"])
def test_read_run_prompt_diagnostics_returns_defaults_when_package_cannot_be_read(
    tmp_path,
    package_kind,
):
    package_path = tmp_path / "run-state.zip"
    if package_kind == "invalid-utf8":
        _write_invalid_utf8_package(package_path)
    else:
        package_path.write_bytes(b"not a zip archive")
    app, artifact_id = _register_artifact(tmp_path, package_path)

    diagnostics = _read_run_prompt_diagnostics(app, artifact_id)

    assert diagnostics["available"] is False
    assert diagnostics["budgeted"] is False
    assert diagnostics["primaryEstimated"] is None
    assert diagnostics["maxPromptTokens"] is None
    assert diagnostics["repairPassCount"] is None
    assert diagnostics["calls"] == []


@pytest.mark.parametrize(
    "diagnostics",
    [
        _valid_diagnostics(
            prompt_token_totals=[{"call": "primary", "estimated": True}]
        ),
        _valid_diagnostics(
            prompt_token_totals=[{"call": "primary", "estimated": -1}]
        ),
        _valid_diagnostics(
            prompt_token_totals=[{"call": "primary", "estimated": 0}],
            budget={"max_prompt_tokens": 0},
        ),
        _valid_diagnostics(
            prompt_token_totals=[{"call": "primary", "estimated": 0}],
            budget={"max_prompt_tokens": -1},
        ),
        _valid_diagnostics(repair_pass_count=_MISSING),
        _valid_diagnostics(repair_pass_count=True),
        _valid_diagnostics(repair_pass_count=-1),
    ],
)
def test_read_run_prompt_diagnostics_rejects_invalid_numeric_shapes(
    tmp_path,
    diagnostics,
):
    package_path = _write_diagnostics_package(tmp_path / "run-state.zip", diagnostics)
    app, artifact_id = _register_artifact(tmp_path, package_path)

    result = _read_run_prompt_diagnostics(app, artifact_id)

    assert result["available"] is True
    assert result["budgeted"] is False


def test_read_run_prompt_diagnostics_rejects_over_budget_primary_estimate(tmp_path):
    package_path = _write_diagnostics_package(
        tmp_path / "run-state.zip",
        _valid_diagnostics(
            prompt_token_totals=[{"call": "primary", "estimated": 12001}]
        ),
    )
    app, artifact_id = _register_artifact(tmp_path, package_path)

    diagnostics = _read_run_prompt_diagnostics(app, artifact_id)

    assert diagnostics["available"] is True
    assert diagnostics["budgeted"] is False
    assert diagnostics["primaryEstimated"] == 12001
    assert diagnostics["maxPromptTokens"] == 12000
    assert diagnostics["repairPassCount"] == 0
    assert diagnostics["calls"] == ["primary"]


def test_read_run_prompt_diagnostics_does_not_echo_malformed_sentinel_values(tmp_path):
    sentinel = "PRIVATE_SENTINEL"
    package_path = _write_diagnostics_package(
        tmp_path / "run-state.zip",
        {
            "prompt_token_totals": [
                {"call": "primary", "estimated": sentinel},
                {"call": sentinel, "estimated": 1},
                {"call": {"leak": sentinel}, "estimated": 1},
            ],
            "budget": {"max_prompt_tokens": sentinel},
            "repair_pass_count": sentinel,
        },
    )
    app, artifact_id = _register_artifact(tmp_path, package_path)

    diagnostics = _read_run_prompt_diagnostics(app, artifact_id)
    report_text = json.dumps(diagnostics, ensure_ascii=False)

    assert diagnostics["available"] is True
    assert diagnostics["budgeted"] is False
    assert diagnostics["primaryEstimated"] is None
    assert diagnostics["maxPromptTokens"] is None
    assert diagnostics["repairPassCount"] is None
    assert diagnostics["calls"] == ["primary"]
    assert sentinel not in report_text


def test_read_run_prompt_diagnostics_accepts_valid_bounded_primary_estimate(tmp_path):
    package_path = _write_diagnostics_package(
        tmp_path / "run-state.zip",
        _valid_diagnostics(),
    )
    app, artifact_id = _register_artifact(tmp_path, package_path)

    diagnostics = _read_run_prompt_diagnostics(app, artifact_id)

    assert diagnostics["available"] is True
    assert diagnostics["budgeted"] is True
    assert diagnostics["primaryEstimated"] == 100
    assert diagnostics["maxPromptTokens"] == 12000
    assert diagnostics["repairPassCount"] == 0
    assert diagnostics["calls"] == ["primary"]
