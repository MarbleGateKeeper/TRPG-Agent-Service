import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from trpg_service.library.content import ContentEntryService
from trpg_service.library.publishing import LibraryPublishingService
from trpg_service.library.service import LibraryError, LibraryService
from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)


class ScenarioBridge:
    def __init__(self, *, ok: bool = True):
        self.ok = ok
        self.payloads = []

    def validate(self, artifact_path, schema=None):
        self.payloads.append(json.loads(Path(artifact_path).read_text(encoding="utf-8")))
        return SimpleNamespace(
            ok=self.ok,
            returncode=0 if self.ok else 1,
            stdout="",
            stderr="invalid" if not self.ok else "",
            command=["validate", str(artifact_path)],
        )


class RuleBridge:
    def __init__(self, *, ok: bool = True):
        self.ok = ok
        self.files = {}

    def verify(self, bundle_dir):
        root = Path(bundle_dir)
        self.files = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        return {
            "ok": self.ok,
            "errors": [] if self.ok else ["invalid rule package"],
            "examples": [],
            "contentExamples": [],
            "summary": "ok" if self.ok else "invalid",
        }


def _fixture(tmp_path: Path, *, scenario_ok: bool = True, rule_ok: bool = True):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'publishing.db'}")
    create_tables(engine)
    stores = SimpleNamespace(
        accounts=AccountStore(engine),
        series=SeriesStore(engine),
        grants=PublishGrantStore(engine),
        packages=ContentPackageStore(engine),
        scenarios=ScenarioStore(engine),
        canon=CanonNodeStore(engine),
        achievements=AchievementDefinitionStore(engine),
        entries=ContentEntryStore(engine),
    )
    stores.library = LibraryService(
        accounts=stores.accounts,
        series=stores.series,
        grants=stores.grants,
        content_packages=stores.packages,
        scenarios=stores.scenarios,
        canon_nodes=stores.canon,
        achievements=stores.achievements,
    )
    stores.content = ContentEntryService(stores.entries)
    stores.scenario_bridge = ScenarioBridge(ok=scenario_ok)
    stores.rule_bridge = RuleBridge(ok=rule_ok)
    stores.publishing = LibraryPublishingService(
        library=stores.library,
        content=stores.content,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=stores.scenario_bridge,
        rule_verification_bridge=stores.rule_bridge,
    )
    return stores


def _account(stores, qq_user_id="71001", *, can_create=True):
    return stores.accounts.create(
        qq_user_id=qq_user_id,
        password_hash="hash",
        can_create=can_create,
        status="active",
        now=NOW,
    )


def test_publish_scenario_materializes_gate_then_persists_version_and_documents(tmp_path):
    stores = _fixture(tmp_path)
    author = _account(stores)
    scenario = stores.library.create_scenario(
        author.id,
        name="雾港来信",
        series_id=None,
        now=NOW,
    )
    documents = {
        "scenario": {"meta": {"title": "雾港来信"}, "truth": {"text": "钟声来自海底"}},
        "lobby": {"text": "从酒馆开始。"},
        "player-setup": {"text": "选择一位旧友。"},
    }

    version = stores.publishing.publish_scenario_from_documents(
        author.id,
        scenario.id,
        documents=documents,
        audience_overrides={
            "scenario": {
                "meta": ["group"],
                "truth": ["reveal-on-settlement"],
            },
            "lobby": {"text": ["group"]},
            "player-setup": {"text": ["group"]},
        },
        rule_stack=[],
        background_stack=[],
        min_players=2,
        max_players=5,
        migration_notes="首版",
        now=NOW,
    )

    assert stores.scenario_bridge.payloads == [documents["scenario"]]
    assert version.artifact_id is None
    assert version.version == 1
    assert stores.content.reassemble(version.id, "scenario") == documents["scenario"]
    assert stores.content.reassemble(version.id, "lobby") == documents["lobby"]


def test_failed_scenario_gate_leaves_no_version_or_entries(tmp_path):
    stores = _fixture(tmp_path, scenario_ok=False)
    author = _account(stores)
    scenario = stores.library.create_scenario(
        author.id,
        name="坏稿",
        series_id=None,
        now=NOW,
    )

    with pytest.raises(LibraryError, match="engine_validation_failed"):
        stores.publishing.publish_scenario_from_documents(
            author.id,
            scenario.id,
            documents={"scenario": {"meta": {"title": "坏稿"}}},
            audience_overrides={},
            rule_stack=[],
            background_stack=[],
            min_players=None,
            max_players=None,
            migration_notes=None,
            now=NOW,
        )

    assert stores.scenarios.versions_for(scenario.id) == []
    assert stores.entries.entries_for_version("missing") == []


def test_publish_preflight_preserves_creator_and_owner_guards(tmp_path):
    stores = _fixture(tmp_path)
    author = _account(stores)
    intruder = _account(stores, "71002")
    scenario = stores.library.create_scenario(
        author.id,
        name="私稿",
        series_id=None,
        now=NOW,
    )
    stores.accounts.set_flags(author.id, can_create=False, now=NOW)

    with pytest.raises(LibraryError, match="creator_capability_required"):
        stores.publishing.publish_scenario_from_documents(
            author.id,
            scenario.id,
            documents={"scenario": {"meta": {"title": "私稿"}}},
            audience_overrides={},
            rule_stack=[],
            background_stack=[],
            min_players=None,
            max_players=None,
            migration_notes=None,
            now=NOW,
        )
    with pytest.raises(LibraryError, match="not_found"):
        stores.publishing.publish_scenario_from_documents(
            intruder.id,
            scenario.id,
            documents={"scenario": {"meta": {"title": "私稿"}}},
            audience_overrides={},
            rule_stack=[],
            background_stack=[],
            min_players=None,
            max_players=None,
            migration_notes=None,
            now=NOW,
        )

    assert stores.scenario_bridge.payloads == []


def test_publish_rule_package_materializes_files_and_persists_rows(tmp_path):
    stores = _fixture(tmp_path)
    author = _account(stores)
    package = stores.library.create_content_package(
        author.id,
        name="钟楼规则",
        kind="rule",
        overlay=False,
        series_id=None,
        now=NOW,
    )
    documents = {
        "engine.py": "def resolve(request):\n    return request\n",
        "schemas/request.schema.json": {"type": "object"},
        "rules.md": "# 钟楼规则",
    }

    version = stores.publishing.publish_rule_package_from_documents(
        author.id,
        package.id,
        documents=documents,
        audiences_by_document={
            "engine.py": ["service"],
            "schemas/request.schema.json": ["service"],
            "rules.md": ["owner"],
        },
        migration_notes="首版",
        now=NOW,
    )

    assert stores.rule_bridge.files["engine.py"].startswith(b"def resolve")
    assert json.loads(stores.rule_bridge.files["schemas/request.schema.json"]) == {
        "type": "object"
    }
    assert version.artifact_id is None
    assert stores.content.reassemble(version.id, "engine.py").startswith("def resolve")
    assert stores.content.reassemble(version.id, "schemas/request.schema.json") == {
        "type": "object"
    }


def test_failed_rule_gate_leaves_no_version(tmp_path):
    stores = _fixture(tmp_path, rule_ok=False)
    author = _account(stores)
    package = stores.library.create_content_package(
        author.id,
        name="坏规则",
        kind="rule",
        overlay=False,
        series_id=None,
        now=NOW,
    )

    with pytest.raises(LibraryError, match="engine_validation_failed"):
        stores.publishing.publish_rule_package_from_documents(
            author.id,
            package.id,
            documents={"engine.py": "def resolve(request): return request"},
            audiences_by_document={"engine.py": ["service"]},
            migration_notes=None,
            now=NOW,
        )

    assert stores.packages.versions_for(package.id) == []

