import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import update

from tests.unit.test_card_upgrade_fork import _upgrade_game
from tests.unit.test_table_invites_cards import _game
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    MemberAudience,
    PackageStage,
)
from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.artifact_repository import add_artifact
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord, CharacterCardRecord
from trpg_service.tables.card_validation import CardSchemaResolver, CardSchemaValidator
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError

NOW = datetime(2042, 2, 2, tzinfo=UTC)
CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "stats": {
            "type": "object",
            "properties": {
                "resolve": {"type": "integer", "minimum": 1},
            },
            "required": ["resolve"],
        }
    },
    "required": ["stats"],
    "additionalProperties": False,
}


def _content(game) -> ContentEntryService:
    return ContentEntryService(ContentEntryStore(game.cards.engine))


def _validator(game, artifact_root: Path) -> CardSchemaValidator:
    return CardSchemaValidator(
        CardSchemaResolver(
            engine=game.cards.engine,
            entries=ContentEntryStore(game.cards.engine),
            content_packages=game.library.content_packages,
            artifact_root=artifact_root,
        )
    )


def _service(game, artifact_root: Path) -> CardService:
    return CardService(
        cards=game.cards,
        table_service=game.tables_service,
        validator=_validator(game, artifact_root),
    )


def _persist_inline(game, version_id: str, schema) -> None:
    _content(game).persist_document(
        version_id,
        "rule-package",
        {"contentSchema": schema},
        audience_by_key={"contentSchema": ["owner"]},
    )


def _persist_reference(game, version_id: str, reference: str, schema) -> None:
    content = _content(game)
    content.persist_document(
        version_id,
        "rule-package",
        {"contentSchema": reference},
        audience_by_key={"contentSchema": ["owner"]},
    )
    content.persist_document(
        version_id,
        reference,
        schema,
        audience_by_key={key: ["service"] for key in schema},
    )


def _write_rule_artifact(
    artifact_root: Path,
    schema: dict,
    *,
    declare_schema: bool = True,
    schema_role: str = "rule-schema",
) -> Path:
    members = [
        ArtifactMember(
            id="rule.manifest",
            path="content/rule-package.json",
            role="rule-package-manifest",
            media_type="application/json",
            schema="rule-package",
            sha256="",
            size_bytes=0,
            summary="Rule package manifest.",
            audiences=(MemberAudience("service"),),
        ),
        ArtifactMember(
            id="rule.content-schema",
            path="content/content-schema.json",
            role=schema_role,
            media_type="application/schema+json",
            schema=None,
            sha256="",
            size_bytes=0,
            summary="Character content schema.",
            audiences=(MemberAudience("service"),),
        ),
    ]
    rule_manifest = {"kind": "rule-package"}
    if declare_schema:
        rule_manifest["contentSchema"] = "content-schema.json"
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="rule-package",
            schema_version="1.0",
            id="rule.card-schema",
            title="Card schema rules",
            stage=PackageStage(produced_by="import", handoff_to="none"),
            primary_member_id="rule.manifest",
            created_at=NOW,
            source={"type": "test"},
            capabilities={},
            dependencies=[],
        ),
        members=members,
        member_contents={
            "rule.manifest": rule_manifest,
            "rule.content-schema": schema,
        },
    )
    return ArtifactPackageWriter(artifact_root).write(spec).path


def _add_artifact_version(
    game,
    artifact_root: Path,
    schema: dict,
    *,
    declare_schema: bool = True,
    schema_role: str = "rule-schema",
) -> str:
    path = _write_rule_artifact(
        artifact_root,
        schema,
        declare_schema=declare_schema,
        schema_role=schema_role,
    )
    payload = path.read_bytes()
    with session_scope(game.cards.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                path=path.relative_to(artifact_root).as_posix(),
                sha256=sha256(payload).hexdigest(),
                size_bytes=len(payload),
                validation_status="valid",
                package_format_version=ARTIFACT_FORMAT_VERSION,
                package_kind="artifact-package",
                domain_type="rule-package",
                stage_produced_by="import",
                stage_handoff_to="none",
                primary_member_id="rule.manifest",
                manifest={},
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id
    current = game.library.content_packages.get_version(game.rule_v1_id)
    assert current is not None
    return game.library.publish_content_package_version(
        game.author_id,
        current.package_id,
        artifact_id=artifact_id,
        migration_notes=None,
        now=NOW,
    ).id


def test_inline_row_schema_accepts_valid_sheet_and_reports_stable_first_path(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_inline(game, game.rule_v1_id, CARD_SCHEMA)
    validator = _validator(game, tmp_path / "artifacts")

    validator.validate({"stats": {"resolve": 2}}, game.rule_v1_id)

    with pytest.raises(TableError) as error:
        validator.validate({"stats": {"resolve": 0}}, game.rule_v1_id)

    assert error.value.reason == "card_sheet_invalid"
    assert error.value.details == {"summary": "$.stats.resolve: 0 is less than the minimum of 1"}


def test_metadata_reference_reassembles_multi_key_schema_document(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_reference(
        game,
        game.rule_v1_id,
        "schemas/content-schema.json",
        CARD_SCHEMA,
    )
    resolver = _validator(game, tmp_path / "artifacts").resolver

    resolved = resolver.resolve(game.rule_v1_id)

    assert resolved is not None
    assert resolved.schema == CARD_SCHEMA
    assert resolved.source == "row:rule-package/contentSchema"


def test_canonical_imported_member_row_is_used_without_metadata(tmp_path):
    game = _game(tmp_path, min_players=1)
    _content(game).persist_entry(
        version_ref=game.rule_v1_id,
        document="schemas/content.schema.json",
        document_key="$",
        payload=CARD_SCHEMA,
        audience=["service"],
        position=0,
    )
    resolver = _validator(game, tmp_path / "artifacts").resolver

    resolved = resolver.resolve(game.rule_v1_id)

    assert resolved is not None
    assert resolved.schema == CARD_SCHEMA
    assert resolved.source == "row:schemas/content.schema.json"


def test_original_artifact_manifest_reference_is_fallback(tmp_path):
    game = _game(tmp_path, min_players=1)
    artifact_root = tmp_path / "artifacts"
    version_id = _add_artifact_version(game, artifact_root, CARD_SCHEMA)
    resolver = _validator(game, artifact_root).resolver

    resolved = resolver.resolve(version_id)

    assert resolved is not None
    assert resolved.schema == CARD_SCHEMA
    assert resolved.source == "artifact:rule-package-manifest/contentSchema"


def test_original_artifact_canonical_rule_schema_is_fallback(tmp_path):
    game = _game(tmp_path, min_players=1)
    artifact_root = tmp_path / "artifacts"
    version_id = _add_artifact_version(
        game,
        artifact_root,
        CARD_SCHEMA,
        declare_schema=False,
    )
    resolver = _validator(game, artifact_root).resolver

    resolved = resolver.resolve(version_id)

    assert resolved is not None
    assert resolved.schema == CARD_SCHEMA
    assert resolved.source == "artifact:canonical-content-schema"


def test_original_artifact_ignores_non_rule_schema_canonical_member(tmp_path):
    game = _game(tmp_path, min_players=1)
    artifact_root = tmp_path / "artifacts"
    version_id = _add_artifact_version(
        game,
        artifact_root,
        CARD_SCHEMA,
        declare_schema=False,
        schema_role="content-entry",
    )
    resolver = _validator(game, artifact_root).resolver

    assert resolver.resolve(version_id) is None


def test_version_without_content_schema_allows_any_json_object(tmp_path, caplog):
    game = _game(tmp_path, min_players=1)
    validator = _validator(game, tmp_path / "artifacts")

    with caplog.at_level(logging.WARNING, logger="trpg_service.tables.card_validation"):
        validator.validate({"completely": {"freeform": True}}, game.rule_v1_id)

    assert caplog.records == []


@pytest.mark.parametrize(
    "declaration",
    [
        {"type": "SECRET_INVALID_SCHEMA_TYPE"},
        "schemas/SECRET_MISSING_SCHEMA.json",
    ],
)
def test_corrupt_or_missing_schema_allows_action_with_sanitized_audit(
    tmp_path,
    caplog,
    declaration,
):
    game = _game(tmp_path, min_players=1)
    _persist_inline(game, game.rule_v1_id, declaration)
    validator = _validator(game, tmp_path / "artifacts")

    with caplog.at_level(logging.WARNING, logger="trpg_service.tables.card_validation"):
        validator.validate({"sheetSecret": "DO_NOT_LOG"}, game.rule_v1_id)

    [record] = caplog.records
    assert record.event == "card_schema_definition_invalid"
    assert record.versionId == game.rule_v1_id
    assert record.source == "row:rule-package/contentSchema"
    assert record.exceptionType
    assert "SECRET" not in record.getMessage()
    assert "DO_NOT_LOG" not in record.getMessage()


def test_content_entry_read_failure_allows_action_with_sanitized_audit(
    tmp_path,
    caplog,
    monkeypatch,
):
    game = _game(tmp_path, min_players=1)

    def fail_read(self, version_ref, *, audiences=None):
        raise RuntimeError("SECRET_STORAGE_FAILURE")

    monkeypatch.setattr(ContentEntryStore, "entries_for_version", fail_read)
    validator = _validator(game, tmp_path / "artifacts")

    with caplog.at_level(logging.WARNING, logger="trpg_service.tables.card_validation"):
        validator.validate({"sheetSecret": "DO_NOT_LOG"}, game.rule_v1_id)

    [record] = caplog.records
    assert record.event == "card_schema_definition_invalid"
    assert record.versionId == game.rule_v1_id
    assert record.source == "content-entry-store"
    assert record.exceptionType == "RuntimeError"
    assert "SECRET" not in record.getMessage()
    assert "DO_NOT_LOG" not in record.getMessage()


def test_assign_validates_before_changing_seat_or_table(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_inline(game, game.rule_v1_id, CARD_SCHEMA)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Invalid Hero",
        sheet={"stats": {"resolve": 0}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    service = _service(game, tmp_path / "artifacts")

    with pytest.raises(TableError, match="card_sheet_invalid"):
        service.assign_card(game.host_id, table.id, card.id, now=NOW)

    seat = game.seats.get_by_player(table.id, game.host_id)
    stored_table = game.tables.get(table.id)
    assert seat is not None and seat.card_id is None and seat.ready is False
    assert stored_table is not None and stored_table.status == "preparing"


def test_ready_revalidates_assigned_card_before_changing_state(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_inline(game, game.rule_v1_id, CARD_SCHEMA)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Mutable Hero",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    service = _service(game, tmp_path / "artifacts")
    service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards.update_sheet(
        card.id,
        {"stats": {"resolve": 0}},
        game.rule_v1_id,
        NOW + timedelta(minutes=1),
    )

    with pytest.raises(TableError, match="card_sheet_invalid"):
        service.set_ready(
            game.host_id,
            table.id,
            True,
            now=NOW + timedelta(minutes=2),
        )

    seat = game.seats.get_by_player(table.id, game.host_id)
    stored_table = game.tables.get(table.id)
    assert seat is not None and seat.card_id == card.id and seat.ready is False
    assert stored_table is not None and stored_table.status == "preparing"


def test_ready_false_does_not_require_schema_validation(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_inline(game, game.rule_v1_id, CARD_SCHEMA)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Mutable Hero",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    service = _service(game, tmp_path / "artifacts")
    service.assign_card(game.host_id, table.id, card.id, now=NOW)
    service.set_ready(game.host_id, table.id, True, now=NOW)
    game.cards.update_sheet(card.id, {}, game.rule_v1_id, NOW + timedelta(minutes=1))

    updated = service.set_ready(
        game.host_id,
        table.id,
        False,
        now=NOW + timedelta(minutes=2),
    )

    assert updated.ready is False


def test_ready_rejects_card_upgraded_for_a_different_pinned_table(tmp_path):
    game = _game(tmp_path, min_players=1)
    table_v1 = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Shared Hero",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table_v1.id, card.id, now=NOW)
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    game.library.publish_scenario_version(
        game.author_id,
        scenario.id,
        rule_stack=[game.rule_v2_id],
        background_stack=[],
        min_players=1,
        max_players=3,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(minutes=1),
    )
    game.groups.add("group-2")
    table_v2 = game.tables_service.open_table(
        game.host_id,
        "group-2",
        game.scenario_code,
        now=NOW + timedelta(minutes=2),
    )
    game.cards_service.upgrade_card(
        game.host_id,
        table_v2.id,
        card.id,
        {"stats": {"resolve": 3}},
        game.rule_v2_id,
        now=NOW + timedelta(minutes=3),
    )

    with pytest.raises(TableError, match="card_version_mismatch"):
        game.cards_service.set_ready(
            game.host_id,
            table_v1.id,
            True,
            now=NOW + timedelta(minutes=4),
        )

    seat = game.seats.get_by_player(table_v1.id, game.host_id)
    stored_table = game.tables.get(table_v1.id)
    assert seat is not None and seat.card_id == card.id and seat.ready is False
    assert stored_table is not None and stored_table.status == "preparing"


def test_ready_rejects_retired_assigned_card_without_changing_state(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW,
    )
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Retired Hero",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    with game.cards.engine.begin() as connection:
        connection.execute(
            update(CharacterCardRecord)
            .where(CharacterCardRecord.id == card.id)
            .values(retired=True)
        )

    with pytest.raises(TableError, match="card_not_usable"):
        game.cards_service.set_ready(
            game.host_id,
            table.id,
            True,
            now=NOW + timedelta(minutes=1),
        )

    seat = game.seats.get_by_player(table.id, game.host_id)
    stored_table = game.tables.get(table.id)
    assert seat is not None and seat.card_id == card.id and seat.ready is False
    assert stored_table is not None and stored_table.status == "preparing"


def test_upgrade_validates_before_card_readiness_table_or_snapshot_changes(tmp_path):
    game, table, _, rule_v3, _ = _upgrade_game(tmp_path)
    _persist_inline(game, rule_v3.id, CARD_SCHEMA)
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Stable Hero",
        sheet={"stats": {"resolve": 2}},
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    snapshot = game.snapshots.create(
        card_id=card.id,
        table_id=table.id,
        sheet=card.sheet,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    game.cards_service.set_ready(game.host_id, table.id, True, now=NOW)
    service = _service(game, tmp_path / "artifacts")

    with pytest.raises(TableError, match="card_sheet_invalid"):
        service.upgrade_card(
            game.host_id,
            table.id,
            card.id,
            {"stats": {"resolve": 0}},
            rule_v3.id,
            now=NOW + timedelta(minutes=1),
        )

    stored_card = game.cards.get(card.id)
    seat = game.seats.get_by_player(table.id, game.host_id)
    stored_table = game.tables.get(table.id)
    assert stored_card is not None and stored_card.sheet == {"stats": {"resolve": 2}}
    assert stored_card.rule_version_ref == game.rule_v1_id
    assert seat is not None and seat.ready is True
    assert stored_table is not None and stored_table.status == "ready"
    assert game.snapshots.get(snapshot.id).sheet == {"stats": {"resolve": 2}}


def test_create_app_wires_card_schema_validator(tmp_path):
    artifact_root = tmp_path / "artifacts"
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'app.db'}",
            trpg_artifact_root=artifact_root,
        )
    )

    assert isinstance(app.state.card_schema_resolver, CardSchemaResolver)
    assert isinstance(app.state.card_schema_validator, CardSchemaValidator)
    assert app.state.card_schema_resolver.entries is app.state.content_entry_store
    assert app.state.card_schema_resolver.content_packages is app.state.content_package_store
    assert app.state.card_schema_resolver.artifact_root == artifact_root
    assert app.state.card_service.validator is app.state.card_schema_validator
