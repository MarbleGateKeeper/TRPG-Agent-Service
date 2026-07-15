import pytest

from trpg_service import content_validation
from trpg_service.runners import content_extensions
from trpg_service.tables import card_validation


def test_shape_constraints_report_the_field_name_without_crashing():
    errors = content_validation.check_shape(
        {"rank": 0, "stress": 11, "features": []},
        {
            "fields": {
                "rank": {"type": "integer", "min": 1},
                "stress": {"type": "integer", "max": 10},
                "features": {"type": "array", "minItems": 1},
            }
        },
    )

    assert errors == [
        "rank=0 is below minimum 1",
        "stress=11 exceeds maximum 10",
        "features must contain at least 1 item(s)",
    ]


def test_vocab_references_support_array_paths_keys_and_conditions():
    errors = content_validation.check_vocab_refs(
        {
            "features": [
                {"kind": "skill", "name": "stealth"},
                {"kind": "spell", "name": "meteor"},
            ],
            "stats": {"resolve": 3, "luck": 1},
        },
        [
            {"path": "features[].name", "vocab": "skills", "when": "kind==skill"},
            {"path": "stats", "keysIn": "statNames"},
        ],
        {"skills": ["athletics"], "statNames": ["resolve"]},
    )

    assert errors == [
        "features[].name='stealth' is not in skills",
        "stats key 'luck' is not in statNames",
    ]


def test_runner_and_cards_reuse_the_registry_validation_core():
    assert content_extensions._resolve_sibling_member is content_validation.resolve_sibling_path
    assert content_extensions._registry_documents is content_validation.registry_documents
    assert card_validation._registry_documents is content_validation.registry_documents
    assert content_extensions._build_registry is content_validation.build_registry
    assert card_validation._build_registry is content_validation.build_registry
    assert content_extensions._declaration_for_type is content_validation.declaration_for_type
    assert card_validation._declaration_for_type is content_validation.declaration_for_type
    assert content_extensions._validate_declared_item is content_validation.validate_declared_item
    assert card_validation._validate_declared_item is content_validation.validate_declared_item


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "../private.json",
        ".",
        "nested/./schema.json",
        "nested//schema.json",
        "C:/private.json",
    ],
)
def test_registry_core_resolves_package_local_documents_and_rejects_unsafe_paths(
    unsafe_path,
):
    documents = content_validation.registry_documents(
        "rules/rule-package.json",
        {"contentSchema": "content-schema.json", "vocab": "vocab.json"},
    )

    assert documents == content_validation.RegistryDocuments(
        content_schema="rules/content-schema.json",
        vocab="rules/vocab.json",
    )
    with pytest.raises(
        content_validation.ContentRegistryError,
        match="content_schema_path_invalid",
    ):
        content_validation.registry_documents(
            "rules/rule-package.json",
            {"contentSchema": unsafe_path},
        )


def test_registry_core_builds_selects_and_validates_declared_types():
    registry = content_validation.build_registry(
        {
            "types": {
                "career": {
                    "shape": {
                        "required": ["rank"],
                        "fields": {"rank": {"type": "integer", "min": 1}},
                    },
                    "vocabRefs": [{"path": "school", "vocab": "schools"}],
                }
            }
        },
        {"schools": ["lunar"]},
    )

    declaration = content_validation.declaration_for_type(registry, "career")

    assert declaration is not None
    assert content_validation.validate_declared_item(
        {"rank": 0, "school": "solar"},
        declaration,
        registry.vocab,
    ) == [
        "rank=0 is below minimum 1",
        "school='solar' is not in schools",
    ]
    assert content_validation.declaration_for_type(registry, "unknown") is None
    assert content_validation.build_registry({"types": {}}).vocab == {}
    with pytest.raises(content_validation.ContentRegistryError, match="vocab_invalid"):
        content_validation.build_registry({"types": {}}, None)
    with pytest.raises(
        content_validation.ContentRegistryError,
        match="content_type_declaration_invalid",
    ):
        content_validation.validate_declared_item(
            {"rank": 1},
            {"shape": {"fields": {"rank": {"type": []}}}},
            {},
        )
