from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from fastapi.testclient import TestClient

from tests.integration.test_build_workbench_api import (
    FakeNotificationDispatcher,
    _package_confirmation_ledger,
    authenticate_owner,
    create_stage_session,
    issue_owner_token,
    make_source_root,
    owner_cookie_client,
    ready_scenario_workspace,
    scenario_workspace,
)
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.ai.providers.metrics import InstrumentedModelProvider, ModelProviderMetrics
from trpg_service.build_workbench.review_blocks import (
    derive_review_blocks,
    record_review_block_decision,
    record_review_block_shown,
)
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.stage_sessions.build_patch_tools import StageBuildPatchTools
from trpg_service.stage_sessions.types import StageSessionResult
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact
from trpg_service.texts import build_workbench_seal_notification


def test_three_package_types_seal_and_download(tmp_path, monkeypatch):
    product_cases = [
        (
            "scenario",
            _scenario_ready_workspace,
            "scenarioBundle",
            "seal_scenario_bundle",
            "scenario-bundle",
            b"sealed scenario bundle",
        ),
        (
            "background-package",
            _background_ready_workspace,
            "backgroundPackage",
            "seal_background_package",
            "background-package",
            b"sealed background package",
        ),
        (
            "rule-package",
            _rule_ready_workspace,
            "rulePackage",
            "seal_rule_package",
            "rule-package",
            b"sealed rule package",
        ),
    ]
    artifact_ids: dict[str, str] = {}
    artifact_bytes: dict[str, bytes] = {}

    class FakeBundleTools:
        pass

    def make_sealer(product_type: str, result_key: str, artifact_id: str):
        def seal_product(self, request, workspace):
            workspace.setdefault("buildWorkbench", {}).setdefault("session", {})[
                "sealedArtifacts"
            ] = {product_type: {"artifactId": artifact_id}}
            return {
                "ok": True,
                result_key: {
                    "artifactId": artifact_id,
                    "draftId": workspace["draftVersions"][-1]["id"],
                },
            }

        return seal_product

    for index, (product_type, workspace_factory, result_key, method_name, kind, body) in enumerate(
        product_cases,
        start=1,
    ):
        client = owner_cookie_client(
            tmp_path / f"client-{index}",
            workspace=workspace_factory(group_id="group-100", owner_user_id="owner-200"),
        )
        artifact_id = _register_downloadable_artifact(
            client,
            tmp_path,
            stage_session_id="stg_workbench_api",
            group_id="group-100",
            owner_user_id="owner-200",
            kind=kind,
            body=body,
            filename=f"{product_type}.zip",
        )
        artifact_ids[product_type] = artifact_id
        artifact_bytes[product_type] = body
        setattr(
            FakeBundleTools,
            method_name,
            make_sealer(product_type, result_key, artifact_id),
        )

        monkeypatch.setattr(
            "trpg_service.api.build_workbench._bundle_tools",
            lambda request: FakeBundleTools(),
        )

        sealed = client.post(
            "/build-workbench/api/seal",
            json={"productType": product_type},
        )
        downloaded = client.get(
            f"/build-workbench/api/artifacts/{artifact_id}/download",
        )

        assert sealed.status_code == 200
        assert sealed.json()[result_key]["artifactId"] == artifact_id
        assert downloaded.status_code == 200
        assert downloaded.content == body

    assert set(artifact_ids) == {"scenario", "background-package", "rule-package"}


def test_author_edit_ai_mapping_apply_then_seal_has_no_patch_blocker(tmp_path, monkeypatch):
    client = owner_cookie_client(tmp_path, workspace=ready_scenario_workspace())
    created = client.post(
        "/build-workbench/api/patch-proposals",
        json={
            "reviewBlockId": "rb:scenario:premise",
            "authorEditedMarkdown": "A meteor opens the observatory vault.",
        },
    )
    assert created.status_code == 200
    proposal_id = created.json()["proposal"]["id"]

    class ScriptedRunner:
        def __init__(self, stage_session_service):
            self.stage_session_service = stage_session_service

        async def send_message(self, **kwargs):
            with session_scope(client.app.state.engine) as session:
                record = session.get(StageSessionRecord, kwargs["stage_session_id"])
                workspace = deepcopy(record.workspace)
                StageBuildPatchTools().map_patch_proposal(
                    {
                        "proposalId": kwargs["selected_patch_proposal_id"],
                        "structuredPatch": [
                            {
                                "op": "replace",
                                "path": "/premise",
                                "value": "A meteor opens the observatory vault.",
                            }
                        ],
                    },
                    workspace,
                )
                record.workspace = workspace
                session.flush()
            return StageSessionResult(public_replies=["Mapped."])

    monkeypatch.setattr(
        "trpg_service.api.build_workbench.BuildWorkbenchSessionRunner",
        ScriptedRunner,
    )

    mapped = client.post(
        "/build-workbench/api/messages",
        json={
            "text": "Map the author edit.",
            "selectedPatchProposalId": proposal_id,
        },
    )
    applied = client.post(f"/build-workbench/api/patch-proposals/{proposal_id}/apply")
    readiness = client.get("/build-workbench/api/readiness")

    assert mapped.status_code == 200
    assert applied.status_code == 200
    assert applied.json()["draftVersion"] == 2
    assert readiness.status_code == 200
    blockers = readiness.json()["readiness"]["blockers"]
    assert not any(blocker.get("reason") == "open_patch_proposal" for blocker in blockers)
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        assert record.workspace["buildWorkbench"]["patchProposals"][0]["status"] == "applied"
        assert record.workspace["draftVersions"][-1]["version"] == 2


def test_model_seal_converges_downloads_and_notifies_group(tmp_path, monkeypatch):
    client = owner_cookie_client(tmp_path, workspace=ready_scenario_workspace())
    dispatcher = FakeNotificationDispatcher()
    client.app.state.napcat_dispatcher = dispatcher
    artifact_body = b"model sealed scenario bundle"
    artifact_id = _register_downloadable_artifact(
        client,
        tmp_path,
        stage_session_id="stg_workbench_api",
        group_id="group-100",
        owner_user_id="owner-200",
        kind="scenario-bundle",
        body=artifact_body,
        filename="model-sealed.zip",
    )

    class FakeRunner:
        def __init__(self, stage_session_service):
            self.stage_session_service = stage_session_service

        async def send_message(self, **kwargs):
            with session_scope(client.app.state.engine) as session:
                record = session.get(StageSessionRecord, kwargs["stage_session_id"])
                workspace = deepcopy(record.workspace)
                session_data = workspace["buildWorkbench"]["session"]
                session_data["status"] = "sealed"
                session_data["sealedArtifacts"] = {
                    "scenario": {"artifactId": artifact_id},
                }
                record.workspace = workspace
                session.flush()
            return StageSessionResult(public_replies=["Sealed by model."])

    monkeypatch.setattr(
        "trpg_service.api.build_workbench.BuildWorkbenchSessionRunner",
        FakeRunner,
    )

    message_response = client.post(
        "/build-workbench/api/messages",
        json={"text": "Seal this scenario."},
    )
    download_response = client.get(
        f"/build-workbench/api/artifacts/{artifact_id}/download",
    )

    assert message_response.status_code == 200
    assert download_response.status_code == 200
    assert download_response.content == artifact_body
    assert dispatcher.group_messages == [
        {
            "groupId": "group-100",
            "text": build_workbench_seal_notification("Cobalt Observatory", "scenario"),
        }
    ]
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        session_data = record.workspace["buildWorkbench"]["session"]
        assert record.status == "sealed"
        assert session_data["status"] == "sealed"
        assert session_data["sealedArtifactIds"] == [artifact_id]
        assert record.workspace["buildWorkbench"]["deliveryNotifications"][0]["status"] == "sent"


def test_stage_profile_references_are_indexed_not_inlined_in_messages(tmp_path):
    source_root = make_source_root(tmp_path / "skill-source")
    references_dir = source_root / "skills" / "build-world" / "references"
    references_dir.mkdir(exist_ok=True)
    large_reference = "REFERENCE_BODY_SENTINEL " + ("x" * 180_000)
    (references_dir / "worldgen-protocol.md").write_text(
        "# Worldgen Protocol\n\n" + large_reference,
        encoding="utf-8",
    )
    (references_dir / "canon-fidelity.md").write_text(
        "# Canon Fidelity\n\n" + large_reference,
        encoding="utf-8",
    )
    provider = CaptureProvider("Profile indexed.")
    metrics = ModelProviderMetrics()
    app = create_app(
        settings=Settings(
            trpg_skill_source=source_root,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_db_url=f"sqlite:///{tmp_path / 'profiles.db'}",
            fake_build_response="unused",
            model_response_cache_enabled=False,
        )
    )
    app.state.stage_session_service.provider = InstrumentedModelProvider(provider, metrics)
    client = TestClient(app)
    create_stage_session(client, workspace=ready_scenario_workspace())
    token = issue_owner_token(client)
    authenticate_owner(client, token)

    response = client.post(
        "/build-workbench/api/messages",
        json={"text": "Use the build profile."},
    )

    assert response.status_code == 200
    assert provider.requests
    system_prompt = provider.requests[0].messages[0]["content"]
    assert len(system_prompt) < 120_000
    assert "STAGE_PROFILE_REFERENCE_INDEX" in system_prompt
    assert "- worldgen-protocol.md: Worldgen Protocol" in system_prompt
    assert "- canon-fidelity.md: Canon Fidelity" in system_prompt
    assert "REFERENCE_BODY_SENTINEL" not in system_prompt


class CaptureProvider:
    def __init__(self, text: str):
        self.text = text
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.text, raw={"provider": "capture"})


def _register_downloadable_artifact(
    client: TestClient,
    tmp_path: Path,
    *,
    stage_session_id: str,
    group_id: str,
    owner_user_id: str,
    kind: str,
    body: bytes,
    filename: str,
) -> str:
    artifact_path = tmp_path / "download-artifacts" / stage_session_id / filename
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_bytes(body)
    with session_scope(client.app.state.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind=kind,
                project_id=None,
                path=str(artifact_path),
                sha256="7" * 64,
                size_bytes=len(body),
                validation_status="valid",
                validation_report=None,
                source={
                    "type": "build-world-stage",
                    "stageSessionId": stage_session_id,
                    "ownerUserId": owner_user_id,
                    "groupId": group_id,
                },
            ),
        )
        return artifact.id


def _scenario_ready_workspace(*, group_id: str, owner_user_id: str) -> dict:
    workspace = ready_scenario_workspace()
    workspace["buildWorkbench"]["session"]["groupId"] = group_id
    workspace["buildWorkbench"]["session"]["ownerUserId"] = owner_user_id
    return workspace


def _background_ready_workspace(*, group_id: str, owner_user_id: str) -> dict:
    workspace = scenario_workspace(group_id=group_id, owner_user_id=owner_user_id)
    workspace["draftVersions"] = [
        {
            "id": "draft_bg_1",
            "draftType": "background-package",
            "version": 1,
            "title": "Old City",
            "content": {"facts": [{"id": "gate", "text": "The gate remembers."}]},
            "validation": {"ok": True},
        }
    ]
    workspace["buildWorkspace"] = {
        "confirmationLedgers": {
            "background-package": _package_confirmation_ledger(
                "background-package",
                "draft_bg_1",
                1,
            ),
        }
    }
    _accept_all_review_blocks(workspace)
    return workspace


def _rule_ready_workspace(*, group_id: str, owner_user_id: str) -> dict:
    workspace = scenario_workspace(group_id=group_id, owner_user_id=owner_user_id)
    workspace["draftVersions"] = [
        {
            "id": "draft_rule_1",
            "draftType": "rule-package",
            "version": 1,
            "title": "Lantern Rules",
            "content": {"rules": [{"id": "move", "text": "Roll a lantern die."}]},
            "validation": {"ok": True},
        }
    ]
    workspace["buildWorkspace"] = {
        "confirmationLedgers": {
            "rule-package": _package_confirmation_ledger(
                "rule-package",
                "draft_rule_1",
                1,
            ),
        }
    }
    _accept_all_review_blocks(workspace)
    return workspace


def _accept_all_review_blocks(workspace: dict) -> None:
    for block in derive_review_blocks(workspace):
        record_review_block_shown(workspace, block["id"], f"evt_show_{block['id']}")
        record_review_block_decision(
            workspace,
            block["id"],
            "accepted",
            "Ready.",
            f"evt_accept_{block['id']}",
            "owner-200",
        )
