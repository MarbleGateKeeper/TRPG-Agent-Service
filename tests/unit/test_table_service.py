from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from trpg_service.accounts.service import AccountService
from trpg_service.library.service import LibraryService
from trpg_service.storage.accounts import AccountStore, GroupWhitelistStore, WebSessionStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import (
    AchievementDefinitionStore,
    CanonNodeStore,
    ContentPackageStore,
    PublishGrantStore,
    ScenarioStore,
    SeriesStore,
)
from trpg_service.storage.models import PlayTableRecord
from trpg_service.storage.tables_domain import PlayTableSeatStore, PlayTableStore
from trpg_service.tables.service import TableError, TableService

NOW = datetime(2035, 3, 1, tzinfo=UTC)


@dataclass
class Domain:
    accounts: AccountStore
    groups: GroupWhitelistStore
    library: LibraryService
    tables: PlayTableStore
    seats: PlayTableSeatStore
    service: TableService


def _domain(tmp_path: Path) -> Domain:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'table-service.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    sessions = WebSessionStore(engine)
    groups = GroupWhitelistStore(engine)
    tables = PlayTableStore(engine)
    seats = PlayTableSeatStore(engine)
    library = LibraryService(
        accounts=accounts,
        series=SeriesStore(engine),
        grants=PublishGrantStore(engine),
        content_packages=ContentPackageStore(engine),
        scenarios=ScenarioStore(engine),
        canon_nodes=CanonNodeStore(engine),
        achievements=AchievementDefinitionStore(engine),
    )
    service = TableService(
        accounts=accounts,
        account_service=AccountService(accounts, sessions),
        groups=groups,
        library=library,
        tables=tables,
        seats=seats,
    )
    return Domain(accounts, groups, library, tables, seats, service)


def _account(domain: Domain, qq: str, *, can_create: bool = True, is_admin: bool = False):
    return domain.accounts.create(
        qq_user_id=qq,
        password_hash="hash",
        can_create=can_create,
        is_admin=is_admin,
        now=NOW,
    )


def _scenario(
    domain: Domain,
    author_id: str,
    *,
    name: str,
    publish_level: str,
    with_series: bool = False,
    openable: bool = True,
):
    series = None
    node = None
    if with_series:
        series = domain.library.create_series(author_id, name=f"{name} Series", now=NOW)
    scenario = domain.library.create_scenario(
        author_id,
        name=name,
        series_id=series.id if series else None,
        now=NOW,
    )
    domain.library.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    domain.library.set_publish_level(
        author_id,
        "scenario",
        scenario.id,
        publish_level,
        now=NOW,
    )
    if series:
        node = domain.library.create_canon_node(
            author_id,
            series.id,
            parent_id=None,
            title="Mainline",
            anchored_stack=[],
            accumulated_overlays=[],
            openable=openable,
            now=NOW,
        )
    return scenario, series, node


def test_open_table_uses_group_context_targeted_grants_positive_and_negative(tmp_path):
    domain = _domain(tmp_path)
    author = _account(domain, "30001")
    host = _account(domain, "30002", can_create=False)
    for group_id in ("allowed-group", "denied-group"):
        domain.groups.add(group_id)
    scenario, _, _ = _scenario(
        domain,
        author.id,
        name="Targeted Crossing",
        publish_level="targeted",
    )
    domain.library.grant_subject(
        author.id,
        "scenario",
        scenario.id,
        grantee_type="group",
        grantee_id="allowed-group",
        now=NOW,
    )

    opened = domain.service.open_table(
        host.id,
        "allowed-group",
        scenario.share_code.lower(),
        now=NOW,
    )

    assert opened.host_account_id == host.id
    assert opened.group_id == "allowed-group"
    assert opened.canon_node_id is None
    assert opened.deadline_at == (NOW + timedelta(days=7)).replace(tzinfo=None)
    assert opened.hard_deadline_at == (NOW + timedelta(days=14)).replace(tzinfo=None)
    assert len(domain.tables.list_by_group("allowed-group")) == 1

    with pytest.raises(TableError, match="scenario_not_openable") as exc:
        domain.service.open_table(
            host.id,
            "denied-group",
            scenario.share_code,
            now=NOW,
        )
    assert exc.value.reason == "scenario_not_openable"


def test_open_table_authorization_matrix_and_preparing_concurrency(tmp_path):
    domain = _domain(tmp_path)
    author = _account(domain, "30101")
    host = _account(domain, "30102", can_create=False)
    outsider = _account(domain, "30103")
    domain.groups.add("group-1")
    public, _, _ = _scenario(
        domain,
        author.id,
        name="Public Road",
        publish_level="public",
    )
    targeted, _, _ = _scenario(
        domain,
        author.id,
        name="Named Road",
        publish_level="targeted",
    )
    private, _, _ = _scenario(
        domain,
        author.id,
        name="Private Road",
        publish_level="private",
    )
    domain.library.grant_subject(
        author.id,
        "scenario",
        targeted.id,
        grantee_type="account",
        grantee_id=host.qq_user_id,
        now=NOW,
    )

    first = domain.service.open_table(host.id, "group-1", public.share_code, now=NOW)
    second = domain.service.open_table(host.id, "group-1", public.share_code, now=NOW)
    named = domain.service.open_table(host.id, "group-1", targeted.share_code, now=NOW)
    owned = domain.service.open_table(author.id, "group-1", private.share_code, now=NOW)
    assert {first.status, second.status, named.status, owned.status} == {"preparing"}
    assert len(domain.tables.list_by_group("group-1")) == 4

    with pytest.raises(TableError, match="scenario_not_openable"):
        domain.service.open_table(outsider.id, "group-1", targeted.share_code, now=NOW)
    with pytest.raises(TableError, match="scenario_not_openable"):
        domain.service.open_table(host.id, "group-1", private.share_code, now=NOW)


def test_open_table_requires_active_account_whitelisted_group_and_published_version(tmp_path):
    domain = _domain(tmp_path)
    author = _account(domain, "30201")
    host = _account(domain, "30202")
    banned = _account(domain, "30203")
    domain.accounts.set_status(banned.id, "banned", now=NOW)
    scenario, _, _ = _scenario(
        domain,
        author.id,
        name="Guarded Road",
        publish_level="public",
    )

    with pytest.raises(TableError, match="group_not_whitelisted"):
        domain.service.open_table(host.id, "missing-group", scenario.share_code, now=NOW)
    domain.groups.add("group-1")
    with pytest.raises(TableError, match="account_not_active"):
        domain.service.open_table(banned.id, "group-1", scenario.share_code, now=NOW)
    with pytest.raises(TableError, match="account_not_found"):
        domain.service.open_table("acct_missing", "group-1", scenario.share_code, now=NOW)

    unpublished = domain.library.create_scenario(
        author.id,
        name="Unpublished Road",
        series_id=None,
        now=NOW,
    )
    domain.library.set_publish_level(
        author.id,
        "scenario",
        unpublished.id,
        "public",
        now=NOW,
    )
    with pytest.raises(TableError, match="scenario_unpublished"):
        domain.service.open_table(host.id, "group-1", unpublished.share_code, now=NOW)


def test_open_table_pins_openable_mainline_and_rejects_series_without_one(tmp_path):
    domain = _domain(tmp_path)
    author = _account(domain, "30301")
    host = _account(domain, "30302")
    domain.groups.add("group-1")
    openable, _, node = _scenario(
        domain,
        author.id,
        name="Openable Chronicle",
        publish_level="public",
        with_series=True,
        openable=True,
    )
    blocked, _, _ = _scenario(
        domain,
        author.id,
        name="Closed Chronicle",
        publish_level="public",
        with_series=True,
        openable=False,
    )

    opened = domain.service.open_table(host.id, "group-1", openable.share_code, now=NOW)
    assert opened.canon_node_id == node.id
    with pytest.raises(TableError, match="no_openable_node"):
        domain.service.open_table(host.id, "group-1", blocked.share_code, now=NOW)


def test_host_config_cancel_admin_and_migrate_group_constraints(tmp_path):
    domain = _domain(tmp_path)
    author = _account(domain, "30401")
    host = _account(domain, "30402")
    stranger = _account(domain, "30403")
    admin = _account(domain, "30404", is_admin=True)
    for group_id in ("group-1", "group-2", "group-3"):
        domain.groups.add(group_id)
    scenario, _, _ = _scenario(
        domain,
        author.id,
        name="Movable Road",
        publish_level="public",
    )
    table = domain.service.open_table(host.id, "group-1", scenario.share_code, now=NOW)

    with pytest.raises(TableError, match="not_found"):
        domain.service.update_config(
            stranger.id,
            table.id,
            host_plays=False,
            deadline_at=NOW + timedelta(days=10),
            now=NOW,
        )
    configured = domain.service.update_config(
        host.id,
        table.id,
        host_plays=False,
        deadline_at=NOW + timedelta(days=10),
        now=NOW,
    )
    assert configured.host_plays is False
    assert configured.deadline_at == (NOW + timedelta(days=10)).replace(tzinfo=None)
    assert configured.hard_deadline_at == (NOW + timedelta(days=17)).replace(tzinfo=None)

    occupying = domain.service.open_table(
        host.id,
        "group-2",
        scenario.share_code,
        now=NOW,
    )
    domain.tables.transition(occupying.id, "ready", now=NOW)
    domain.tables.transition(occupying.id, "active", now=NOW)
    with pytest.raises(TableError, match="group_active_table_conflict"):
        domain.service.migrate_group(host.id, table.id, "group-2", now=NOW)
    with session_scope(domain.tables.engine) as session:
        session.execute(
            update(PlayTableRecord)
            .where(PlayTableRecord.id == occupying.id)
            .values(status="suspended")
        )
    migrated = domain.service.migrate_group(host.id, table.id, "group-2", now=NOW)
    assert migrated.group_id == "group-2"

    with pytest.raises(TableError, match="not_found"):
        domain.service.cancel(stranger.id, table.id, now=NOW)
    cancelled = domain.service.cancel(admin.id, table.id, now=NOW)
    assert cancelled.status == "cancelled"


def test_create_app_wires_phase3a_table_service(tmp_path):
    from trpg_service.config import Settings
    from trpg_service.main import create_app

    app = create_app(
        Settings(
            _env_file=None,
            trpg_db_url=f"sqlite:///{tmp_path / 'app.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=tmp_path / "skill",
            model_provider="fake",
            model_response_cache_enabled=False,
        )
    )

    assert app.state.table_service.tables is app.state.play_table_store
    assert app.state.table_service.seats is app.state.play_table_seat_store
