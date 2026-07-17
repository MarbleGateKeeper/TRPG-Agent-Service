from pathlib import Path

import pytest

from tests.support.retrieval_eval import (
    FtsRecallLayer,
    HybridRecallLayer,
    RecallEvalCase,
    load_recall_eval_cases,
)
from tests.unit.test_memory_index import _attach_run_artifact
from tests.unit.test_retrieval_domain import _engine as seeded_engine
from trpg_service.retrieval import MemoryIndexStore

CASES_PATH = Path(__file__).parents[1] / "fixtures" / "retrieval" / "phase8a_recall.json"
CASES = load_recall_eval_cases(CASES_PATH)


@pytest.fixture
def eval_corpus(tmp_path):
    engine = seeded_engine(tmp_path)
    artifact_root = tmp_path / "artifacts"
    _attach_run_artifact(engine, artifact_root)
    MemoryIndexStore(engine, artifact_root).rebuild()
    return engine


@pytest.fixture(params=[FtsRecallLayer, HybridRecallLayer], ids=["fts5", "hybrid"])
def recall_layer(request, eval_corpus):
    return request.param(eval_corpus)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_phase8a_recall_expected_hit_sets(recall_layer, case: RecallEvalCase):
    hits = recall_layer.recall(case, limit=50)

    assert [hit.source_id for hit in hits] == list(case.expected_source_ids)
    for hit in hits:
        assert hit.version_ref
        assert hit.entity_ref


def test_phase8a_eval_fixture_pins_required_negative_categories():
    negative_categories = {
        case.category
        for case in CASES
        if not case.expected_source_ids
    }

    assert {
        "private-cross-table",
        "safety-source",
        "rule-text",
        "cross-series",
        "outside-pinned-spectrum",
        "unadopted-version",
    } <= negative_categories
