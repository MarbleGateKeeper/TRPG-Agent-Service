from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.models import ArtifactRecord, PublishGrantRecord

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _stores(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'library.db'}")
    create_tables(engine)
    return AccountStore(engine), SeriesStore(engine), PublishGrantStore(engine)


def _account(accounts: AccountStore, qq_user_id: str):
    return accounts.create(
        qq_user_id=qq_user_id,
        password_hash="hash",
        now=NOW,
    )


def _artifact(engine, artifact_id: str) -> ArtifactRecord:
    record = ArtifactRecord(
        id=artifact_id,
        kind="artifact-package",
        path=f"packages/{artifact_id}.artifact-package.zip",
        sha256="a" * 64,
        size_bytes=128,
        validation_status="skipped",
        source={"type": "test"},
        created_at=NOW,
    )
    with session_scope(engine) as session:
        session.add(record)
        session.flush()
        session.refresh(record)
        session.expunge(record)
    return record


def test_series_store_creates_reads_updates_and_lists_by_owner(tmp_path):
    accounts, series, _ = _stores(tmp_path)
    owner = _account(accounts, "10001")
    other = _account(accounts, "10002")

    created = series.create(
        owner_account_id=owner.id,
        name="Obsidian Chronicle",
        summary="First summary",
        publish_level="private",
        default_evolution_profile="full",
        now=NOW,
    )
    series.create(
        owner_account_id=other.id,
        name="Other Chronicle",
        now=NOW,
    )

    assert created.id.startswith("ser_")
    assert series.get(created.id).name == "Obsidian Chronicle"
    assert [record.id for record in series.list_by_owner(owner.id)] == [created.id]

    series.update_fields(
        created.id,
        name="Obsidian Chronicle Revised",
        summary=None,
        publish_level="targeted",
        default_evolution_profile="overlay",
        now=NOW + timedelta(hours=1),
    )
    series.set_mainline_node(
        created.id,
        "cnn_future",
        now=NOW + timedelta(hours=2),
    )

    updated = series.get(created.id)
    assert updated.name == "Obsidian Chronicle Revised"
    assert updated.summary is None
    assert updated.publish_level == "targeted"
    assert updated.default_evolution_profile == "overlay"
    assert updated.mainline_node_id == "cnn_future"
    assert updated.updated_at == (NOW + timedelta(hours=2)).replace(tzinfo=None)


def test_series_owner_is_an_account_foreign_key(tmp_path):
    _, series, _ = _stores(tmp_path)

    with pytest.raises(IntegrityError):
        series.create(
            owner_account_id="acct_missing",
            name="Orphaned Chronicle",
            now=NOW,
        )


def test_publish_grants_are_idempotent_unique_listed_and_revoked(tmp_path):
    accounts, series, grants = _stores(tmp_path)
    owner = _account(accounts, "10003")
    subject = series.create(
        owner_account_id=owner.id,
        name="Shared Chronicle",
        now=NOW,
    )

    first = grants.grant(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="account",
        grantee_id="20001",
        now=NOW,
    )
    duplicate = grants.grant(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="account",
        grantee_id="20001",
        now=NOW + timedelta(minutes=1),
    )
    group = grants.grant(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="group",
        grantee_id="30001",
        now=NOW,
    )

    assert first.id == duplicate.id
    assert {record.id for record in grants.grants_for_subject("series", subject.id)} == {
        first.id,
        group.id,
    }
    assert grants.subjects_granted_to("account", "20001", "series") == [subject.id]
    assert grants.subjects_granted_to("group", "30001", "series") == [subject.id]

    assert grants.revoke(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="account",
        grantee_id="20001",
    ) is True
    assert grants.revoke(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="account",
        grantee_id="20001",
    ) is False
    assert grants.subjects_granted_to("account", "20001", "series") == []


def test_publish_grant_database_constraint_rejects_duplicates(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'grant-constraint.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    series = SeriesStore(engine)
    grants = PublishGrantStore(engine)
    owner = _account(accounts, "10004")
    subject = series.create(
        owner_account_id=owner.id,
        name="Unique Grants",
        now=NOW,
    )

    grants.grant(
        subject_type="series",
        subject_id=subject.id,
        grantee_type="account",
        grantee_id="20002",
        now=NOW,
    )

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            session.add(
                PublishGrantRecord(
                    subject_type="series",
                    subject_id=subject.id,
                    grantee_type="account",
                    grantee_id="20002",
                    created_at=NOW,
                )
            )


def test_content_package_store_manages_rule_background_and_overlay_packages(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'packages.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    series = SeriesStore(engine)
    packages = ContentPackageStore(engine)
    owner = _account(accounts, "11001")
    other = _account(accounts, "11002")
    chronicle = series.create(
        owner_account_id=owner.id,
        name="Package Chronicle",
        now=NOW,
    )

    rule = packages.create(
        owner_account_id=owner.id,
        series_id=chronicle.id,
        kind="rule",
        overlay=False,
        name="Gate Rules",
        summary="Rules summary",
        now=NOW,
    )
    background = packages.create(
        owner_account_id=owner.id,
        series_id=chronicle.id,
        kind="background",
        overlay=True,
        name="Aftermath Rumors",
        now=NOW,
    )
    packages.create(
        owner_account_id=other.id,
        series_id=None,
        kind="background",
        overlay=False,
        name="Unrelated Background",
        now=NOW,
    )

    assert rule.id.startswith("cpk_")
    assert packages.get(rule.id).summary == "Rules summary"
    assert packages.get(background.id).overlay is True
    assert {record.id for record in packages.list_by_owner(owner.id)} == {
        rule.id,
        background.id,
    }
    assert {record.id for record in packages.list_by_series(chronicle.id)} == {
        rule.id,
        background.id,
    }


def test_content_package_versions_are_append_only_and_monotonic(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'package-versions.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    packages = ContentPackageStore(engine)
    owner = _account(accounts, "11003")
    package = packages.create(
        owner_account_id=owner.id,
        series_id=None,
        kind="rule",
        overlay=False,
        name="Versioned Rules",
        now=NOW,
    )
    artifact = _artifact(engine, "art_rules_v2")

    first = packages.publish_version(
        package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    second = packages.publish_version(
        package.id,
        artifact_id=artifact.id,
        migration_notes="Replace luck with resolve.",
        now=NOW + timedelta(hours=1),
    )

    assert first.id.startswith("cpv_")
    assert (first.version, first.artifact_id) == (1, None)
    assert (second.version, second.artifact_id) == (2, artifact.id)
    assert second.migration_notes == "Replace luck with resolve."
    assert packages.get_version(second.id).id == second.id
    assert packages.latest_version(package.id).id == second.id
    assert [record.id for record in packages.versions_for(package.id)] == [
        first.id,
        second.id,
    ]


def test_content_package_version_artifact_is_a_foreign_key(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'package-version-fk.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    packages = ContentPackageStore(engine)
    owner = _account(accounts, "11004")
    package = packages.create(
        owner_account_id=owner.id,
        series_id=None,
        kind="background",
        overlay=False,
        name="Background",
        now=NOW,
    )

    with pytest.raises(IntegrityError):
        packages.publish_version(
            package.id,
            artifact_id="art_missing",
            migration_notes=None,
            now=NOW,
        )


def test_scenario_store_manages_series_and_standalone_scenarios(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'scenarios.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    series = SeriesStore(engine)
    scenarios = ScenarioStore(engine)
    owner = _account(accounts, "12001")
    other = _account(accounts, "12002")
    chronicle = series.create(
        owner_account_id=owner.id,
        name="Scenario Chronicle",
        now=NOW,
    )

    series_scenario = scenarios.create(
        owner_account_id=owner.id,
        series_id=chronicle.id,
        name="The Obsidian Gate",
        summary="A gate opens.",
        publish_level="targeted",
        evolution_profile="full",
        now=NOW,
    )
    standalone = scenarios.create(
        owner_account_id=owner.id,
        series_id=None,
        name="One Night Only",
        publish_level="public",
        evolution_profile="card",
        now=NOW,
    )
    scenarios.create(
        owner_account_id=other.id,
        series_id=None,
        name="Other Scenario",
        now=NOW,
    )

    assert series_scenario.id.startswith("scn2_")
    assert scenarios.get(series_scenario.id).publish_level == "targeted"
    assert scenarios.get(standalone.id).series_id is None
    assert {record.id for record in scenarios.list_by_owner(owner.id)} == {
        series_scenario.id,
        standalone.id,
    }
    assert [record.id for record in scenarios.list_by_series(chronicle.id)] == [
        series_scenario.id
    ]


def test_scenario_versions_preserve_ordered_stacks_and_player_contract(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'scenario-versions.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    scenarios = ScenarioStore(engine)
    owner = _account(accounts, "12003")
    scenario = scenarios.create(
        owner_account_id=owner.id,
        series_id=None,
        name="Stacked Scenario",
        now=NOW,
    )
    artifact = _artifact(engine, "art_scenario_v2")

    first = scenarios.publish_version(
        scenario.id,
        rule_stack=["cpv_rule_1", "cpv_rule_2"],
        background_stack=["cpv_background_1", "cpv_background_2"],
        min_players=2,
        max_players=5,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    second = scenarios.publish_version(
        scenario.id,
        rule_stack=["cpv_rule_2", "cpv_rule_1"],
        background_stack=["cpv_background_2"],
        min_players=3,
        max_players=4,
        artifact_id=artifact.id,
        migration_notes="Use the revised opening.",
        now=NOW + timedelta(hours=1),
    )

    assert first.id.startswith("scv_")
    assert first.version == 1
    assert first.rule_stack == ["cpv_rule_1", "cpv_rule_2"]
    assert first.background_stack == ["cpv_background_1", "cpv_background_2"]
    assert (first.min_players, first.max_players) == (2, 5)
    assert second.version == 2
    assert second.rule_stack == ["cpv_rule_2", "cpv_rule_1"]
    assert second.artifact_id == artifact.id
    assert second.migration_notes == "Use the revised opening."
    assert scenarios.get_version(second.id).id == second.id
    assert scenarios.latest_version(scenario.id).id == second.id
    assert [record.id for record in scenarios.versions_for(scenario.id)] == [
        first.id,
        second.id,
    ]


def test_achievement_definitions_are_managed_per_scope(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'achievements.db'}")
    create_tables(engine)
    achievements = AchievementDefinitionStore(engine)

    visible = achievements.create(
        scope_type="series",
        scope_id="ser_scope",
        name="Gatekeeper",
        condition_text="Seal the gate.",
        hidden=False,
        now=NOW,
    )
    hidden = achievements.create(
        scope_type="series",
        scope_id="ser_scope",
        name="Secret Witness",
        condition_text="Learn the hidden name.",
        hidden=True,
        now=NOW + timedelta(minutes=1),
    )
    achievements.create(
        scope_type="scenario",
        scope_id="scn2_scope",
        name="Scenario Only",
        condition_text="Finish the scenario.",
        hidden=False,
        now=NOW,
    )

    assert visible.id.startswith("ach_")
    assert achievements.get(hidden.id).hidden is True
    assert [
        record.id for record in achievements.list_for_scope("series", "ser_scope")
    ] == [visible.id, hidden.id]

    achievements.update(
        visible.id,
        name="Master Gatekeeper",
        condition_text="Seal every gate.",
        hidden=True,
        now=NOW + timedelta(hours=1),
    )
    updated = achievements.get(visible.id)
    assert updated.name == "Master Gatekeeper"
    assert updated.condition_text == "Seal every gate."
    assert updated.hidden is True

    assert achievements.delete(hidden.id) is True
    assert achievements.delete(hidden.id) is False
    assert [
        record.id for record in achievements.list_for_scope("series", "ser_scope")
    ] == [visible.id]
