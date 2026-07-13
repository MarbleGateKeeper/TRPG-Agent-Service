from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from trpg_service.library.service import LibraryError, LibraryService
from trpg_service.library.visibility import viewer_context
from trpg_service.storage.accounts import AccountStore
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


def _fixture(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'library-service.db'}")
    create_tables(engine)
    stores = SimpleNamespace(
        accounts=AccountStore(engine),
        series=SeriesStore(engine),
        grants=PublishGrantStore(engine),
        packages=ContentPackageStore(engine),
        scenarios=ScenarioStore(engine),
        canon=CanonNodeStore(engine),
        achievements=AchievementDefinitionStore(engine),
    )
    stores.service = LibraryService(
        accounts=stores.accounts,
        series=stores.series,
        grants=stores.grants,
        content_packages=stores.packages,
        scenarios=stores.scenarios,
        canon_nodes=stores.canon,
        achievements=stores.achievements,
    )
    return stores


def _account(stores, qq_user_id: str, *, can_create: bool = True, status: str = "active"):
    return stores.accounts.create(
        qq_user_id=qq_user_id,
        password_hash="hash",
        can_create=can_create,
        status=status,
        now=NOW,
    )


def _assert_error(reason: str, operation) -> None:
    with pytest.raises(LibraryError) as caught:
        operation()
    assert caught.value.reason == reason


def test_library_service_manages_owned_works_publish_levels_and_grants(tmp_path):
    stores = _fixture(tmp_path)
    author = _account(stores, "21001")
    viewer = _account(stores, "21002")
    blocked = _account(stores, "21003", can_create=False)

    _assert_error(
        "creator_capability_required",
        lambda: stores.service.create_series(
            blocked.id,
            name="Blocked Work",
            now=NOW,
        ),
    )
    series = stores.service.create_series(
        author.id,
        name="Obsidian Chronicle",
        summary="A persistent world.",
        default_evolution_profile="full",
        now=NOW,
    )
    rule = stores.service.create_content_package(
        author.id,
        name="Gate Rules",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=NOW,
    )
    rule_version = stores.service.publish_content_package_version(
        author.id,
        rule.id,
        artifact_id=None,
        migration_notes="Initial rules.",
        now=NOW,
    )
    scenario = stores.service.create_scenario(
        author.id,
        name="Gatefall",
        series_id=series.id,
        evolution_profile="full",
        now=NOW,
    )

    stores.service.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "targeted",
        now=NOW,
    )
    first_grant = stores.service.grant_subject(
        author.id,
        "scenario",
        scenario.id,
        grantee_type="account",
        grantee_id=viewer.qq_user_id,
        now=NOW,
    )
    duplicate = stores.service.grant_subject(
        author.id,
        "scenario",
        scenario.id,
        grantee_type="account",
        grantee_id=viewer.qq_user_id,
        now=NOW,
    )

    assert first_grant.id == duplicate.id
    assert stores.scenarios.get(scenario.id).publish_level == "targeted"
    assert stores.service.revoke_subject(
        author.id,
        "scenario",
        scenario.id,
        grantee_type="account",
        grantee_id=viewer.qq_user_id,
    ) is True
    works = stores.service.list_works(author.id)
    assert [record.id for record in works.series] == [series.id]
    assert [record.id for record in works.content_packages] == [rule.id]
    assert [record.id for record in works.scenarios] == [scenario.id]
    assert rule_version.version == 1

    _assert_error(
        "not_found",
        lambda: stores.service.create_content_package(
            viewer.id,
            name="Intruding Package",
            kind="background",
            overlay=False,
            series_id=series.id,
            now=NOW,
        ),
    )
    _assert_error(
        "not_found",
        lambda: stores.service.set_publish_level(
            viewer.id,
            "scenario",
            scenario.id,
            "public",
            now=NOW,
        ),
    )


def test_publish_scenario_version_validates_stack_visibility_types_and_players(tmp_path):
    stores = _fixture(tmp_path)
    author = _account(stores, "22001")
    other = _account(stores, "22002")
    scenario = stores.service.create_scenario(
        author.id,
        name="Composite Scenario",
        series_id=None,
        evolution_profile="card",
        now=NOW,
    )
    own_rule = stores.service.create_content_package(
        author.id,
        name="Own Rules",
        kind="rule",
        overlay=False,
        series_id=None,
        now=NOW,
    )
    own_rule_version = stores.service.publish_content_package_version(
        author.id,
        own_rule.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    public_series = stores.series.create(
        owner_account_id=other.id,
        name="Public Backgrounds",
        publish_level="public",
        now=NOW,
    )
    public_background = stores.packages.create(
        owner_account_id=other.id,
        series_id=public_series.id,
        kind="background",
        overlay=False,
        name="Public Background",
        now=NOW,
    )
    public_background_version = stores.packages.publish_version(
        public_background.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    private_series = stores.series.create(
        owner_account_id=other.id,
        name="Private Backgrounds",
        publish_level="private",
        now=NOW,
    )
    private_background = stores.packages.create(
        owner_account_id=other.id,
        series_id=private_series.id,
        kind="background",
        overlay=False,
        name="Private Background",
        now=NOW,
    )
    private_background_version = stores.packages.publish_version(
        private_background.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )

    published = stores.service.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[own_rule_version.id],
        background_stack=[public_background_version.id],
        min_players=2,
        max_players=5,
        artifact_id=None,
        migration_notes="Composite launch.",
        now=NOW,
    )
    assert published.version == 1

    for rule_stack, background_stack in (
        (["cpv_missing"], [public_background_version.id]),
        ([public_background_version.id], [public_background_version.id]),
        ([own_rule_version.id], [own_rule_version.id]),
        ([own_rule_version.id], [private_background_version.id]),
    ):
        _assert_error(
            "stack_reference_invalid",
            lambda rule_stack=rule_stack, background_stack=background_stack: (
                stores.service.publish_scenario_version(
                    author.id,
                    scenario.id,
                    rule_stack=rule_stack,
                    background_stack=background_stack,
                    min_players=2,
                    max_players=5,
                    artifact_id=None,
                    migration_notes=None,
                    now=NOW,
                )
            ),
        )

    for min_players, max_players in ((0, 4), (4, 0), (5, 4)):
        _assert_error(
            "invalid_player_count",
            lambda min_players=min_players, max_players=max_players: (
                stores.service.publish_scenario_version(
                    author.id,
                    scenario.id,
                    rule_stack=[own_rule_version.id],
                    background_stack=[public_background_version.id],
                    min_players=min_players,
                    max_players=max_players,
                    artifact_id=None,
                    migration_notes=None,
                    now=NOW,
                )
            ),
        )

    _assert_error(
        "not_found",
        lambda: stores.service.publish_scenario_version(
            other.id,
            scenario.id,
            rule_stack=[own_rule_version.id],
            background_stack=[public_background_version.id],
            min_players=2,
            max_players=5,
            artifact_id=None,
            migration_notes=None,
            now=NOW,
        ),
    )
    assert [record.version for record in stores.scenarios.versions_for(scenario.id)] == [1]


def test_create_canon_node_validates_parent_and_anchors_and_sets_first_root_mainline(
    tmp_path,
):
    stores = _fixture(tmp_path)
    author = _account(stores, "23001")
    series = stores.service.create_series(
        author.id,
        name="Canon Service Chronicle",
        now=NOW,
    )
    other_series = stores.service.create_series(
        author.id,
        name="Other Canon",
        now=NOW,
    )
    background = stores.service.create_content_package(
        author.id,
        name="Base Background",
        kind="background",
        overlay=False,
        series_id=series.id,
        now=NOW,
    )
    background_version = stores.service.publish_content_package_version(
        author.id,
        background.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )

    root = stores.service.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="Root",
        anchored_stack=[background_version.id],
        accumulated_overlays=[],
        now=NOW,
    )
    child = stores.service.create_canon_node(
        author.id,
        series.id,
        parent_id=root.id,
        title="Child",
        anchored_stack=[background_version.id],
        accumulated_overlays=[],
        now=NOW,
    )

    assert stores.series.get(series.id).mainline_node_id == root.id
    assert stores.canon.get(child.id).parent_id == root.id
    _assert_error(
        "invalid_parent",
        lambda: stores.service.create_canon_node(
            author.id,
            other_series.id,
            parent_id=root.id,
            title="Cross-series",
            anchored_stack=[],
            accumulated_overlays=[],
            now=NOW,
        ),
    )
    _assert_error(
        "stack_reference_invalid",
        lambda: stores.service.create_canon_node(
            author.id,
            series.id,
            parent_id=root.id,
            title="Bad Anchor",
            anchored_stack=["cpv_missing"],
            accumulated_overlays=[],
            now=NOW,
        ),
    )


def test_visible_lists_apply_owner_targeted_account_group_public_and_banned_matrix(
    tmp_path,
):
    stores = _fixture(tmp_path)
    author = _account(stores, "24001")
    targeted = _account(stores, "24002")
    group_viewer = _account(stores, "24003")
    stranger = _account(stores, "24004")
    banned = _account(stores, "24005", status="banned")

    series_by_level = {}
    scenarios_by_level = {}
    for level in ("private", "targeted-account", "targeted-group", "public"):
        publish_level = "targeted" if level.startswith("targeted") else level
        series = stores.series.create(
            owner_account_id=author.id,
            name=f"Series {level}",
            publish_level=publish_level,
            now=NOW,
        )
        scenario = stores.scenarios.create(
            owner_account_id=author.id,
            series_id=series.id,
            name=f"Scenario {level}",
            publish_level=publish_level,
            evolution_profile="full",
            now=NOW,
        )
        series_by_level[level] = series
        scenarios_by_level[level] = scenario

    for subject_type, subjects in (
        ("series", series_by_level),
        ("scenario", scenarios_by_level),
    ):
        stores.grants.grant(
            subject_type=subject_type,
            subject_id=subjects["targeted-account"].id,
            grantee_type="account",
            grantee_id=targeted.qq_user_id,
            now=NOW,
        )
        stores.grants.grant(
            subject_type=subject_type,
            subject_id=subjects["targeted-group"].id,
            grantee_type="group",
            grantee_id="group-1",
            now=NOW,
        )

    def visible_ids(account, groups=()):
        context = viewer_context(account, groups)
        return (
            {record.id for record in stores.service.list_visible_series(context)},
            {record.id for record in stores.service.list_visible_scenarios(context)},
        )

    all_series = {record.id for record in series_by_level.values()}
    all_scenarios = {record.id for record in scenarios_by_level.values()}
    assert visible_ids(author) == (all_series, all_scenarios)
    assert visible_ids(targeted) == (
        {series_by_level["targeted-account"].id, series_by_level["public"].id},
        {scenarios_by_level["targeted-account"].id, scenarios_by_level["public"].id},
    )
    assert visible_ids(group_viewer, {"group-1"}) == (
        {series_by_level["targeted-group"].id, series_by_level["public"].id},
        {scenarios_by_level["targeted-group"].id, scenarios_by_level["public"].id},
    )
    assert visible_ids(stranger) == (
        {series_by_level["public"].id},
        {scenarios_by_level["public"].id},
    )
    assert visible_ids(banned, {"group-1"}) == (set(), set())
