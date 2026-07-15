import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from tests.unit.test_table_invites_cards import _game
from trpg_service.library.content import ContentEntryService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.tables.card_validation import (
    CardMechanicsValidator,
    PlayTableAuditStore,
)
from trpg_service.tables.cards import CardService
from trpg_service.tables.service import TableError

NOW = datetime(2046, 5, 6, tzinfo=UTC)
_NO_VOCAB = object()


def _persist_document(
    game,
    version_id: str,
    document: str,
    payload,
    *,
    document_role: str | None = None,
) -> None:
    audience_by_key = (
        {key: ["service"] for key in payload} if isinstance(payload, dict) else {"$": ["service"]}
    )
    ContentEntryService(ContentEntryStore(game.cards.engine)).persist_document(
        version_id,
        document,
        payload,
        audience_by_key=audience_by_key,
        document_role=document_role,
    )


def _persist_registry(
    game,
    version_id: str,
    type_definition,
    *,
    manifest_document: str = "rules/rule-package.json",
    content_schema_ref="content-schema.json",
    vocab_payload=_NO_VOCAB,
) -> None:
    manifest = {"meta": {"id": version_id}, "contentSchema": content_schema_ref}
    if vocab_payload is not _NO_VOCAB:
        manifest["vocab"] = "vocab.json"
    _persist_document(
        game,
        version_id,
        manifest_document,
        manifest,
    )
    if content_schema_ref == "content-schema.json":
        _persist_document(
            game,
            version_id,
            "rules/content-schema.json",
            {"types": {"career": type_definition}},
        )
    if vocab_payload is not _NO_VOCAB:
        _persist_document(
            game,
            version_id,
            "rules/vocab.json",
            vocab_payload,
        )


def _validator(game) -> CardMechanicsValidator:
    return CardMechanicsValidator(PlayTableAuditStore(game.cards.engine))


def _validate(game, sheet: dict, rule_stack: list[str], *, table_id="tbl_test"):
    with session_scope(game.cards.engine) as session:
        _validator(game).validate(
            session,
            sheet,
            rule_stack,
            table_id=table_id,
            seat_id=None,
            now=NOW,
        )


def _open_single_player_table(game, *, rule_stack: list[str] | None = None):
    scenario = game.library.scenarios.get_by_share_code(game.scenario_code)
    assert scenario is not None
    if rule_stack is not None:
        game.library.publish_scenario_version(
            game.author_id,
            scenario.id,
            rule_stack=rule_stack,
            background_stack=[],
            min_players=1,
            max_players=3,
            artifact_id=None,
            migration_notes=None,
            now=NOW,
        )
    return game.tables_service.open_table(
        game.host_id,
        "group-1",
        game.scenario_code,
        now=NOW + timedelta(minutes=1),
    )


def _assigned_card(game, table, sheet: dict):
    card = game.cards_service.create_card(
        game.host_id,
        series_id=game.series_id,
        name="Registry Hero",
        sheet=sheet,
        rule_version_ref=game.rule_v1_id,
        now=NOW,
    )
    game.cards_service.assign_card(game.host_id, table.id, card.id, now=NOW)
    return card


def test_sheet_without_mechanics_passes_without_reading_registries(tmp_path):
    game = _game(tmp_path, min_players=1)

    _validate(game, {"name": "Freeform", "notes": {"anything": True}}, ["missing"])


def test_rule_only_mechanics_pass_without_content_registry_lookup(tmp_path):
    game = _game(tmp_path, min_players=1)

    _validate(
        game,
        {"mechanics": [{"ruleRef": "resolve.check", "params": {"difficulty": 2}}]},
        [game.rule_v1_id],
    )


def test_content_reference_passes_when_the_stack_has_no_registry(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 1}},
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {"rank": 99}}]},
        [game.rule_v1_id],
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.not-installed", "params": {}}]},
        [game.rule_v1_id],
    )


def test_array_backed_catalog_resolves_logical_ids_and_validates_items(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        [
            {"id": "career.watcher", "type": "career", "rank": 1},
            {"id": "career.novice", "type": "career", "rank": 0},
        ],
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {
            "shape": {
                "required": ["rank"],
                "fields": {"rank": {"type": "integer", "min": 1}},
            }
        },
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {}}]},
        [game.rule_v1_id],
    )
    with pytest.raises(ValueError, match="card_sheet_invalid"):
        _validate(
            game,
            {"mechanics": [{"contentRef": "career.novice", "params": {}}]},
            [game.rule_v1_id],
        )


def test_array_backed_catalog_matching_typeless_item_is_unknown(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        [{"id": "career.typeless", "rank": 1}],
    )
    _persist_registry(game, game.rule_v1_id, {"shape": {}})

    with pytest.raises(ValueError, match="card_content_type_unknown"):
        _validate(
            game,
            {"mechanics": [{"contentRef": "career.typeless", "params": {}}]},
            [game.rule_v1_id],
        )


@pytest.mark.parametrize(
    ("first_payload", "second_payload"),
    [
        pytest.param(
            {"first": {"id": "career.duplicate", "type": "career", "rank": 1}},
            {"second": {"id": "career.duplicate", "type": "career", "rank": 2}},
            id="object-object",
        ),
        pytest.param(
            [{"id": "career.duplicate", "type": "career", "rank": 1}],
            {"second": {"id": "career.duplicate", "type": "career", "rank": 2}},
            id="array-object",
        ),
        pytest.param(
            {"first": {"id": "career.duplicate", "type": "career", "rank": 1}},
            [{"id": "career.duplicate", "type": "career", "rank": 2}],
            id="object-array",
        ),
    ],
)
def test_duplicate_logical_id_within_one_version_is_unknown(
    tmp_path,
    first_payload,
    second_payload,
):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/first.json",
        first_payload,
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content/second.json",
        second_payload,
    )
    _persist_registry(game, game.rule_v1_id, {"shape": {}})

    with pytest.raises(ValueError, match="card_content_type_unknown"):
        _validate(
            game,
            {"mechanics": [{"contentRef": "career.duplicate", "params": {}}]},
            [game.rule_v1_id],
        )


def test_duplicate_logical_id_across_versions_uses_first_stack_match(tmp_path):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Alternate Duplicate Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        [{"id": "career.shared", "type": "career", "rank": 2}],
    )
    _persist_document(
        game,
        alternate_version.id,
        "content/careers.json",
        [{"id": "career.shared", "type": "career", "rank": 0}],
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {"fields": {"rank": {"type": "integer", "min": 1}}}},
    )
    sheet = {"mechanics": [{"contentRef": "career.shared", "params": {}}]}

    _validate(game, sheet, [game.rule_v1_id, alternate_version.id])
    with pytest.raises(ValueError, match="card_sheet_invalid"):
        _validate(game, sheet, [alternate_version.id, game.rule_v1_id])


def test_unresolved_reference_in_array_catalog_passes_without_registry(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        [{"id": "career.watcher", "type": "career", "rank": 1}],
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.not-installed", "params": {}}]},
        [game.rule_v1_id],
    )


def test_mechanics_registry_validates_referenced_item_not_params(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 0}},
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {
            "shape": {
                "required": ["rank"],
                "fields": {"rank": {"type": "integer", "min": 1}},
            }
        },
    )

    with pytest.raises(ValueError, match="card_sheet_invalid"):
        _validate(
            game,
            {"mechanics": [{"contentRef": "career.watcher", "params": {"rank": 99}}]},
            [game.rule_v1_id],
        )


@pytest.mark.parametrize(
    "item",
    [
        {"contentRef": "cet_unresolved", "params": {}},
        {"contentRef": "TYPELESS", "params": {}},
        {"contentRef": "feature.unknown", "params": {}},
    ],
)
def test_unknown_or_unresolved_content_type_has_a_stable_rejection(
    tmp_path,
    item,
):
    game = _game(tmp_path, min_players=1)
    if item["contentRef"] == "TYPELESS":
        _persist_document(
            game,
            game.rule_v1_id,
            "content/careers.json",
            {"watcher": {"id": "career.typeless", "rank": 1}},
        )
        item = {**item, "contentRef": "career.typeless"}
    elif item["contentRef"] == "feature.unknown":
        _persist_document(
            game,
            game.rule_v1_id,
            "content/features.json",
            {"unknown": {"id": "feature.unknown", "type": "feature", "rank": 1}},
        )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {"required": ["rank"]}},
    )

    with pytest.raises(ValueError, match="card_content_type_unknown"):
        _validate(game, {"mechanics": [item]}, [game.rule_v1_id])


def test_first_stack_package_declaring_the_type_owns_validation(tmp_path):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Alternate Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    for version_id in (game.rule_v1_id, alternate_version.id):
        _persist_document(
            game,
            version_id,
            "content/careers.json",
            {"watcher": {"id": "career.watcher", "type": "career", "rank": 4}},
        )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {"fields": {"rank": {"type": "integer", "min": 5}}}},
    )
    _persist_registry(
        game,
        alternate_version.id,
        {"shape": {"fields": {"rank": {"type": "integer", "max": 5}}}},
    )
    sheet = {"mechanics": [{"contentRef": "career.watcher", "params": {}}]}

    with pytest.raises(ValueError, match="card_sheet_invalid"):
        _validate(game, sheet, [game.rule_v1_id, alternate_version.id])
    _validate(game, sheet, [alternate_version.id, game.rule_v1_id])


def test_canonical_manifest_loads_optional_package_local_vocab(tmp_path):
    game = _game(tmp_path, min_players=1)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {
            "watcher": {
                "id": "career.watcher",
                "type": "career",
                "school": "lunar",
            },
            "outsider": {
                "id": "career.outsider",
                "type": "career",
                "school": "void",
            },
        },
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "rule-package.json",
        {
            "entry": "engine.py",
            "contentSchema": "content-schema.json",
            "vocab": "vocab.json",
        },
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content-schema.json",
        {"types": {"career": {"vocabRefs": [{"path": "school", "vocab": "schools"}]}}},
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "vocab.json",
        {"schools": ["lunar"]},
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {}}]},
        [game.rule_v1_id],
    )
    with pytest.raises(ValueError, match="card_sheet_invalid"):
        _validate(
            game,
            {"mechanics": [{"contentRef": "career.outsider", "params": {}}]},
            [game.rule_v1_id],
        )


def test_explicit_non_object_manifest_role_fails_open_once_and_readiness_commits(
    tmp_path,
):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "rules/custom-manifest.json",
        ["RULE-MANIFEST-CANARY"],
        document_role="rule-package-manifest",
    )
    _assigned_card(
        game,
        table,
        {
            "mechanics": [{"contentRef": "career.not-installed", "params": {}}],
            "private": "CARD-SHEET-CANARY",
        },
    )
    service = CardService(game.cards, game.tables_service, _validator(game))

    ready = service.set_ready(game.host_id, table.id, True, now=NOW)

    assert ready.ready is True
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_registry_invalid"
    assert audit.payload == {
        "ruleVersionId": game.rule_v1_id,
        "reason": "rule_manifest_invalid",
    }
    assert "CANARY" not in json.dumps(audit.payload)


def test_explicit_object_manifest_without_registry_remains_opted_out(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "rules/custom-manifest.json",
        {"meta": {"id": game.rule_v1_id}},
        document_role="rule-package-manifest",
    )
    _assigned_card(
        game,
        table,
        {"mechanics": [{"contentRef": "career.not-installed", "params": {}}]},
    )
    service = CardService(game.cards, game.tables_service, _validator(game))

    ready = service.set_ready(game.host_id, table.id, True, now=NOW)

    assert ready.ready is True
    assert PlayTableAuditStore(game.cards.engine).list_for_table(table.id) == []


@pytest.mark.parametrize("unsafe_ref", ["/secret.json", "..\\secret.json", "../secret.json"])
def test_corrupt_registry_path_fails_open_with_redacted_persistent_audit(
    tmp_path,
    unsafe_ref,
):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {
            "watcher": {
                "id": "career.watcher",
                "type": "career",
                "rank": 0,
                "private": "CARD-CONTENT-CANARY",
            }
        },
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {}},
        content_schema_ref=unsafe_ref,
    )

    _validate(
        game,
        {
            "mechanics": [{"contentRef": "career.watcher", "params": {}}],
            "private": "CARD-SHEET-CANARY",
        },
        [game.rule_v1_id],
        table_id=table.id,
    )

    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_registry_invalid"
    assert audit.payload == {
        "ruleVersionId": game.rule_v1_id,
        "reason": "content_schema_path_invalid",
    }
    encoded = json.dumps(audit.payload)
    assert unsafe_ref not in encoded
    assert "CARD-CONTENT-CANARY" not in encoded
    assert "CARD-SHEET-CANARY" not in encoded
    assert "exception" not in encoded.casefold()
    assert "prompt" not in encoded.casefold()


def test_corrupt_type_declaration_fails_open_and_is_audited(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 0}},
    )
    _persist_registry(game, game.rule_v1_id, "CORRUPT-DECLARATION-CANARY")

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {}}]},
        [game.rule_v1_id],
        table_id=table.id,
    )

    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.payload == {
        "ruleVersionId": game.rule_v1_id,
        "reason": "content_type_declaration_invalid",
    }
    assert "CORRUPT-DECLARATION-CANARY" not in json.dumps(audit.payload)


@pytest.mark.parametrize(
    ("type_definition", "vocab_payload"),
    [
        pytest.param({"shape": []}, _NO_VOCAB, id="shape-not-object"),
        pytest.param(
            {"shape": {"required": "rank"}},
            _NO_VOCAB,
            id="required-not-list",
        ),
        pytest.param(
            {"shape": {"required": ["rank", 1]}},
            _NO_VOCAB,
            id="required-item-not-string",
        ),
        pytest.param(
            {"shape": {"fields": []}},
            _NO_VOCAB,
            id="fields-not-object",
        ),
        pytest.param(
            {"shape": {"fields": {"rank": "CORRUPT-FIELD-CANARY"}}},
            _NO_VOCAB,
            id="field-spec-not-object",
        ),
        pytest.param(
            {"shape": {"fields": {"rank": {"type": "uuid"}}}},
            _NO_VOCAB,
            id="field-type-unsupported",
        ),
        pytest.param(
            {"shape": {"fields": {"rank": {"type": []}}}},
            _NO_VOCAB,
            id="field-type-not-string",
        ),
        pytest.param(
            {"shape": {"fields": {"rank": {"min": True}}}},
            _NO_VOCAB,
            id="field-min-boolean",
        ),
        pytest.param(
            {"shape": {"fields": {"rank": {"max": "ten"}}}},
            _NO_VOCAB,
            id="field-max-not-number",
        ),
        pytest.param(
            {"shape": {"fields": {"tags": {"minItems": -1}}}},
            _NO_VOCAB,
            id="field-min-items-negative",
        ),
        pytest.param(
            {"shape": {"fields": {"tags": {"minItems": True}}}},
            _NO_VOCAB,
            id="field-min-items-boolean",
        ),
        pytest.param(
            {"vocabRefs": {}},
            _NO_VOCAB,
            id="vocab-refs-not-list",
        ),
        pytest.param(
            {"vocabRefs": ["CORRUPT-VOCAB-REF-CANARY"]},
            _NO_VOCAB,
            id="vocab-ref-not-object",
        ),
        pytest.param(
            {"vocabRefs": [{"vocab": "schools"}]},
            {"schools": []},
            id="vocab-ref-path-missing",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school", "vocab": "schools", "keysIn": "schools"}]},
            {"schools": []},
            id="vocab-ref-selector-ambiguous",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school"}]},
            {"schools": []},
            id="vocab-ref-selector-missing",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school", "vocab": ""}]},
            {"schools": []},
            id="vocab-ref-name-empty",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school", "vocab": "schools", "when": 1}]},
            {"schools": []},
            id="vocab-ref-when-not-string",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school", "vocab": "schools"}]},
            {"schools": "CORRUPT-VOCAB-CANARY"},
            id="vocab-not-list",
        ),
        pytest.param(
            {"vocabRefs": [{"path": "school", "vocab": "schools"}]},
            {"other": []},
            id="vocab-name-missing",
        ),
    ],
)
def test_nested_corrupt_declaration_fails_open_once_and_readiness_commits(
    tmp_path,
    type_definition,
    vocab_payload,
):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {
            "watcher": {
                "id": "career.watcher",
                "type": "career",
                "rank": 1,
                "school": "lunar",
                "private": "CARD-CONTENT-CANARY",
            }
        },
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        type_definition,
        vocab_payload=vocab_payload,
    )
    _assigned_card(
        game,
        table,
        {
            "mechanics": [{"contentRef": "career.watcher", "params": {}}],
            "private": "CARD-SHEET-CANARY",
        },
    )

    service = CardService(game.cards, game.tables_service, _validator(game))
    ready = service.set_ready(game.host_id, table.id, True, now=NOW)

    assert ready.ready is True
    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.kind == "card_registry_invalid"
    assert audit.payload == {
        "ruleVersionId": game.rule_v1_id,
        "reason": "content_type_declaration_invalid",
    }
    encoded = json.dumps(audit.payload)
    assert "CANARY" not in encoded
    assert "exception" not in encoded.casefold()
    assert "prompt" not in encoded.casefold()


@pytest.mark.parametrize(
    ("content_ref", "item_payload"),
    [
        pytest.param("career.not-installed", None, id="unresolved"),
        pytest.param(
            "career.typeless",
            {"typeless": {"id": "career.typeless", "rank": 1}},
            id="typeless",
        ),
    ],
)
def test_unknown_content_hard_gate_precedes_mixed_stack_corruption(
    tmp_path,
    content_ref,
    item_payload,
):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Valid Unrelated Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    if item_payload is not None:
        _persist_document(
            game,
            game.rule_v1_id,
            "content/careers.json",
            item_payload,
        )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {}},
        content_schema_ref="../corrupt.json",
    )
    _persist_registry(game, alternate_version.id, {"shape": {}})
    table = _open_single_player_table(
        game,
        rule_stack=[game.rule_v1_id, alternate_version.id],
    )

    with session_scope(game.cards.engine) as session:
        with pytest.raises(ValueError, match="card_content_type_unknown"):
            _validator(game).validate(
                session,
                {"mechanics": [{"contentRef": content_ref, "params": {}}]},
                [game.rule_v1_id, alternate_version.id],
                table_id=table.id,
                seat_id=None,
                now=NOW,
            )

    assert PlayTableAuditStore(game.cards.engine).list_for_table(table.id) == []


def test_corrupt_registry_before_typed_item_owner_still_fails_open(tmp_path):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Valid Later Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 1}},
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {}},
        content_schema_ref="../corrupt.json",
    )
    _persist_registry(game, alternate_version.id, {"shape": {}})
    table = _open_single_player_table(
        game,
        rule_stack=[game.rule_v1_id, alternate_version.id],
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {}}]},
        [game.rule_v1_id, alternate_version.id],
        table_id=table.id,
    )

    [audit] = PlayTableAuditStore(game.cards.engine).list_for_table(table.id)
    assert audit.payload == {
        "ruleVersionId": game.rule_v1_id,
        "reason": "content_schema_path_invalid",
    }


def test_corrupt_registry_fail_open_does_not_skip_later_unknown_references(tmp_path):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Valid Later Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 1}},
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {}},
        content_schema_ref="../corrupt.json",
    )
    _persist_registry(game, alternate_version.id, {"shape": {}})
    table = _open_single_player_table(
        game,
        rule_stack=[game.rule_v1_id, alternate_version.id],
    )

    with pytest.raises(ValueError, match="card_content_type_unknown"):
        _validate(
            game,
            {
                "mechanics": [
                    {"contentRef": "career.watcher", "params": {}},
                    {"contentRef": "career.not-installed", "params": {}},
                ]
            },
            [game.rule_v1_id, alternate_version.id],
            table_id=table.id,
        )


def test_first_valid_owner_is_not_bypassed_by_a_later_corrupt_registry(tmp_path):
    game = _game(tmp_path, min_players=1)
    alternate = game.library.create_content_package(
        game.author_id,
        name="Corrupt Later Rules",
        kind="rule",
        overlay=False,
        series_id=game.series_id,
        now=NOW,
    )
    alternate_version = game.library.publish_content_package_version(
        game.author_id,
        alternate.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    table = _open_single_player_table(
        game,
        rule_stack=[game.rule_v1_id, alternate_version.id],
    )
    _persist_document(
        game,
        game.rule_v1_id,
        "content/careers.json",
        {"watcher": {"id": "career.watcher", "type": "career", "rank": 2}},
    )
    _persist_registry(
        game,
        game.rule_v1_id,
        {"shape": {"fields": {"rank": {"type": "integer", "min": 1}}}},
    )
    _persist_registry(
        game,
        alternate_version.id,
        {"shape": {}},
        content_schema_ref="../corrupt.json",
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "career.watcher", "params": {}}]},
        [game.rule_v1_id, alternate_version.id],
        table_id=table.id,
    )

    assert PlayTableAuditStore(game.cards.engine).list_for_table(table.id) == []


def test_ordinary_content_with_content_schema_field_is_not_a_rule_manifest(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _persist_document(
        game,
        game.rule_v1_id,
        "content/items.json",
        {
            "oddity": {
                "id": "item.oddity",
                "type": "item",
                "contentSchema": "../PRIVATE-PATH-CANARY",
            }
        },
    )

    _validate(
        game,
        {"mechanics": [{"contentRef": "item.not-installed", "params": {}}]},
        [game.rule_v1_id],
        table_id=table.id,
    )

    assert PlayTableAuditStore(game.cards.engine).list_for_table(table.id) == []


class RecordingValidator:
    def __init__(self) -> None:
        self.calls = []

    def validate(
        self,
        session,
        sheet,
        rule_stack,
        *,
        table_id,
        seat_id,
        now,
    ) -> None:
        self.calls.append(
            {
                "sheet": deepcopy(sheet),
                "ruleStack": list(rule_stack),
                "tableId": table_id,
                "seatId": seat_id,
                "inTransaction": session.in_transaction(),
            }
        )


def test_set_ready_invokes_stack_scoped_validation_inside_storage_transaction(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _assigned_card(game, table, {"mechanics": []})
    validator = RecordingValidator()
    service = CardService(game.cards, game.tables_service, validator)

    ready = service.set_ready(game.host_id, table.id, True, now=NOW)

    assert ready.ready is True
    assert validator.calls == [
        {
            "sheet": {"mechanics": []},
            "ruleStack": [game.rule_v1_id],
            "tableId": table.id,
            "seatId": ready.id,
            "inTransaction": True,
        }
    ]


def test_adaptation_confirmation_validates_against_the_full_fixed_stack(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(
        game,
        rule_stack=[game.rule_v1_id, game.rule_v2_id],
    )
    card = _assigned_card(game, table, {"rank": 1})
    validator = RecordingValidator()
    service = CardService(game.cards, game.tables_service, validator)

    adapted = service.upgrade_card(
        game.host_id,
        table.id,
        card.id,
        {"rank": 2},
        game.rule_v2_id,
        now=NOW,
    )

    assert validator.calls == [
        {
            "sheet": {"rank": 2},
            "ruleStack": [game.rule_v1_id, game.rule_v2_id],
            "tableId": table.id,
            "seatId": adapted.id,
            "inTransaction": True,
        }
    ]


def test_ready_transaction_cannot_validate_one_revision_and_ready_another(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _assigned_card(game, table, {"revision": "A"})
    validation_started = Event()
    release_validation = Event()
    validated = []

    class BlockingValidator:
        def validate(
            self,
            session,
            sheet,
            rule_stack,
            *,
            table_id,
            seat_id,
            now,
        ) -> None:
            validated.append(deepcopy(sheet))
            validation_started.set()
            if not release_validation.wait(timeout=5):
                raise RuntimeError("validation release timed out")

    service = CardService(game.cards, game.tables_service, BlockingValidator())
    with ThreadPoolExecutor(max_workers=2) as executor:
        ready_future = executor.submit(
            service.set_ready,
            game.host_id,
            table.id,
            True,
            now=NOW,
        )
        assert validation_started.wait(timeout=2)
        update_future = executor.submit(
            game.cards_service.update_working_copy,
            game.host_id,
            table.id,
            {"revision": "B"},
            now=NOW + timedelta(seconds=1),
        )
        release_validation.set()
        assert ready_future.result(timeout=5).ready is True
        assert update_future.result(timeout=5).ready is False

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert validated == [{"revision": "A"}]
    assert seat.working_sheet == {"revision": "B"}
    assert seat.ready is False


def test_validation_rejection_rolls_back_readiness(tmp_path):
    game = _game(tmp_path, min_players=1)
    table = _open_single_player_table(game)
    _assigned_card(game, table, {"revision": "A"})

    class RejectingValidator(RecordingValidator):
        def validate(self, *args, **kwargs) -> None:
            super().validate(*args, **kwargs)
            raise ValueError("card_content_type_unknown")

    service = CardService(game.cards, game.tables_service, RejectingValidator())

    with pytest.raises(TableError, match="card_content_type_unknown"):
        service.set_ready(game.host_id, table.id, True, now=NOW)

    seat = game.seats.get_by_player(table.id, game.host_id)
    assert seat.ready is False
    assert game.tables.get(table.id).status == "preparing"
