from trpg_service.storage.group_job_manager import DatabaseGroupJobManager


def test_prepare_character_draft_intent_ignores_plain_casting_choice(tmp_path):
    manager = DatabaseGroupJobManager(engine=None, artifact_root=tmp_path)

    assert not manager._has_character_draft_intent("I want to be the Keeper.")


def test_prepare_character_draft_intent_detects_embedded_character_details(tmp_path):
    manager = DatabaseGroupJobManager(engine=None, artifact_root=tmp_path)

    assert manager._has_character_draft_intent(
        "I want to be the Keeper. My character is Lin, a careful archivist."
    )


def test_prepare_optional_rules_intent_ignores_plain_difficulty_preference(tmp_path):
    manager = DatabaseGroupJobManager(engine=None, artifact_root=tmp_path)

    assert not manager._has_optional_rules_intent(
        "Can we make the table more tense without changing the premise?"
    )


def test_prepare_optional_rules_intent_detects_embedded_rule_preference(tmp_path):
    manager = DatabaseGroupJobManager(engine=None, artifact_root=tmp_path)

    assert manager._has_optional_rules_intent(
        "Yes, that is right. I vote for hard and want the scar-clock rule."
    )
