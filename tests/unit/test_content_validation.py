from trpg_service import content_validation
from trpg_service.runners import content_extensions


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


def test_runner_reuses_the_neutral_shape_and_vocab_core():
    assert content_extensions._check_shape is content_validation.check_shape
    assert content_extensions._check_vocab_refs is content_validation.check_vocab_refs
