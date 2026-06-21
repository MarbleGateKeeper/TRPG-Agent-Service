from pathlib import Path

import pytest

from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.floor.delivery_plan import create_delivery_plan
from trpg_service.runners.run_turn import RunTurnRunner


class FakeBridgeResult:
    ok = True
    stdout = "ok"
    stderr = ""
    returncode = 0


class FakeBundleBridge:
    def verify(self, bundle_path: Path):
        return FakeBridgeResult()


class FakeValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        return FakeBridgeResult()


@pytest.mark.asyncio
async def test_run_turn_from_imported_prepared_bundle(db_session, artifact_root, tmp_path):
    source = tmp_path / "demo.prepared-bundle.zip"
    source.write_bytes(b"fake zip")
    registry = ArtifactRegistry(
        artifact_root=artifact_root,
        validation_bridge=FakeValidationBridge(),
        bundle_bridge=FakeBundleBridge(),
    )
    artifact = registry.import_file(db_session, source, source_type="imported-local")
    provider = FakeModelProvider(
        {"run": "〔公开〕The room answers.\n〔私·s1〕You feel watched."}
    )
    runner = RunTurnRunner(provider=provider)

    envelopes = await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=[artifact.id],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
    )
    plan = create_delivery_plan("table_1", envelopes)

    assert plan.deliveries[0].kind == "table-public"
    assert plan.deliveries[1].kind == "seat-private"
    assert plan.deliveries[1].seat_key == "s1"
