from pathlib import Path

from sqlalchemy import event

from trpg_service.storage.cards import CardNodeStore
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.library import ContentPackageStore, ScenarioStore

MAX_BATCH_BIND_PARAMETERS = 500


def test_batch_lookup_chunks_ids_below_sqlite_variable_limit(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'batch-loading.db'}")
    create_tables(engine)
    parameters_by_table = {
        "card_nodes": [],
        "content_package_versions": [],
        "content_packages": [],
        "scenario_versions": [],
    }

    def record_parameters(
        _connection,
        _cursor,
        statement,
        parameters,
        _context,
        _many,
    ):
        normalized = " ".join(statement.lower().split())
        for table_name in parameters_by_table:
            if f" from {table_name} " in normalized:
                parameters_by_table[table_name].append(len(parameters))

    event.listen(engine, "before_cursor_execute", record_parameters)
    try:
        card_ids = [f"card_missing_{index}" for index in range(501)]
        node_ids = [f"cnd_missing_{index}" for index in range(501)]
        version_ids = [f"cpv_missing_{index}" for index in range(501)]
        package_ids = [f"cp_missing_{index}" for index in range(501)]
        scenario_version_ids = [f"scv_missing_{index}" for index in range(501)]
        nodes = CardNodeStore(engine)
        packages = ContentPackageStore(engine)
        scenarios = ScenarioStore(engine)

        assert nodes.trees_for_cards(card_ids) == {
            card_id: [] for card_id in card_ids
        }
        assert nodes.children_by_parent(node_ids) == {
            node_id: [] for node_id in node_ids
        }
        assert packages.versions_by_id(version_ids) == {}
        assert packages.packages_by_id(package_ids) == {}
        assert scenarios.versions_by_id(scenario_version_ids) == {}
    finally:
        event.remove(engine, "before_cursor_execute", record_parameters)

    assert parameters_by_table == {
        "card_nodes": [MAX_BATCH_BIND_PARAMETERS, 1, MAX_BATCH_BIND_PARAMETERS, 1],
        "content_package_versions": [MAX_BATCH_BIND_PARAMETERS, 1],
        "content_packages": [MAX_BATCH_BIND_PARAMETERS, 1],
        "scenario_versions": [MAX_BATCH_BIND_PARAMETERS, 1],
    }
