from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from trpg_service.storage.accounts import AccountStore
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.library import CanonNodeStore, SeriesStore
from trpg_service.storage.models import CanonNodeRecord

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _stores(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'canon.db'}")
    create_tables(engine)
    accounts = AccountStore(engine)
    owner = accounts.create(
        qq_user_id="13001",
        password_hash="hash",
        now=NOW,
    )
    return engine, SeriesStore(engine), CanonNodeStore(engine), owner


def test_canon_tree_stores_root_children_paths_and_version_anchors(tmp_path):
    _, series, canon, owner = _stores(tmp_path)
    chronicle = series.create(
        owner_account_id=owner.id,
        name="Canon Chronicle",
        now=NOW,
    )

    root = canon.create_node(
        series_id=chronicle.id,
        parent_id=None,
        title="Founding",
        summary="The gate was sealed.",
        state_delta={"gate": "sealed"},
        openable=False,
        source_table_id=None,
        anchored_stack=["cpv_base", "scv_opening"],
        accumulated_overlays=["cpv_rumor_1"],
        now=NOW,
    )
    child = canon.create_node(
        series_id=chronicle.id,
        parent_id=root.id,
        title="Gatefall",
        summary=None,
        state_delta={"gate": "open"},
        openable=True,
        source_table_id="tbl_future",
        anchored_stack=["cpv_base", "scv_opening"],
        accumulated_overlays=["cpv_rumor_1", "cpv_rumor_2"],
        now=NOW + timedelta(hours=1),
    )
    series.set_mainline_node(
        chronicle.id,
        child.id,
        now=NOW + timedelta(hours=2),
    )

    assert root.id.startswith("cnn_")
    assert canon.get(root.id).state_delta == {"gate": "sealed"}
    assert [record.id for record in canon.children_of(root.id)] == [child.id]
    assert [record.id for record in canon.list_by_series(chronicle.id)] == [
        root.id,
        child.id,
    ]
    assert [record.id for record in canon.path_to_root(child.id)] == [child.id, root.id]
    assert child.anchored_stack == ["cpv_base", "scv_opening"]
    assert child.accumulated_overlays == ["cpv_rumor_1", "cpv_rumor_2"]
    assert series.get(chronicle.id).mainline_node_id == child.id


def test_canon_openable_flag_can_be_flipped(tmp_path):
    _, series, canon, owner = _stores(tmp_path)
    chronicle = series.create(
        owner_account_id=owner.id,
        name="Openable Chronicle",
        now=NOW,
    )
    node = canon.create_node(
        series_id=chronicle.id,
        parent_id=None,
        title="Root",
        now=NOW,
    )

    canon.set_openable(node.id, True, now=NOW + timedelta(minutes=1))
    assert canon.get(node.id).openable is True
    canon.set_openable(node.id, False, now=NOW + timedelta(minutes=2))
    assert canon.get(node.id).openable is False


def test_canon_parent_must_belong_to_same_series(tmp_path):
    _, series, canon, owner = _stores(tmp_path)
    first = series.create(
        owner_account_id=owner.id,
        name="First Chronicle",
        now=NOW,
    )
    second = series.create(
        owner_account_id=owner.id,
        name="Second Chronicle",
        now=NOW,
    )
    root = canon.create_node(
        series_id=first.id,
        parent_id=None,
        title="First Root",
        now=NOW,
    )

    with pytest.raises(ValueError, match="invalid_parent"):
        canon.create_node(
            series_id=second.id,
            parent_id=root.id,
            title="Cross-series Child",
            now=NOW,
        )
    with pytest.raises(ValueError, match="invalid_parent"):
        canon.create_node(
            series_id=second.id,
            parent_id="cnn_missing",
            title="Missing-parent Child",
            now=NOW,
        )


def test_canon_path_to_root_rejects_cycles_with_bounded_traversal(tmp_path):
    engine, series, canon, owner = _stores(tmp_path)
    chronicle = series.create(
        owner_account_id=owner.id,
        name="Cycle Chronicle",
        now=NOW,
    )
    root = canon.create_node(
        series_id=chronicle.id,
        parent_id=None,
        title="Root",
        now=NOW,
    )
    child = canon.create_node(
        series_id=chronicle.id,
        parent_id=root.id,
        title="Child",
        now=NOW,
    )
    with session_scope(engine) as session:
        session.execute(
            update(CanonNodeRecord)
            .where(CanonNodeRecord.id == root.id)
            .values(parent_id=child.id)
        )

    with pytest.raises(ValueError, match="canon_cycle"):
        canon.path_to_root(child.id)
