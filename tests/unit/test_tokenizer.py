from dataclasses import dataclass
import json
from pathlib import Path

import pytest

from trpg_service.runners.tokenizer import HeuristicTokenizer, TokenCount


@dataclass(frozen=True)
class _DataclassPayload:
    label: str
    count: int


class _JsonPayload:
    def to_json_dict(self):
        return {"kind": "json-payload", "enabled": True}


def test_heuristic_counts_cjk_above_bytes_over_four():
    payload = {"scene": "观测台的钟声再次响起，守望者被惊动了" * 8}

    tokenizer = HeuristicTokenizer()
    result = tokenizer.count(payload)

    assert isinstance(result, TokenCount)
    assert result.method == "heuristic_cjk"
    assert result.cjk_chars > 0

    stable = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    bytes_over_four = max(1, (len(stable.encode("utf-8")) + 3) // 4)
    assert result.tokens > bytes_over_four


def test_heuristic_degrades_without_tiktoken(monkeypatch):
    import trpg_service.runners.tokenizer as tok

    monkeypatch.setattr(tok, "_tiktoken", None)
    result = tok.HeuristicTokenizer().count("hello world")

    assert result.tokens >= 1
    assert result.method == "heuristic_cjk"


def test_heuristic_counts_fullwidth_punctuation_as_cjk():
    fullwidth_string = "．［］｛｝＃"

    result = HeuristicTokenizer().count(fullwidth_string)

    assert result.cjk_chars >= len(fullwidth_string)
    assert result.ascii_chars == 0


def test_heuristic_normalizes_json_safe_payloads():
    payloads = [
        _DataclassPayload(label="dataclass", count=2),
        _JsonPayload(),
        Path("notes/session-one.md"),
        {"tags": {"beta", "alpha"}},
        {1: "a", "2": "b"},
    ]

    for payload in payloads:
        result = HeuristicTokenizer().count(payload)

        assert result.tokens >= 1
        assert result.method == "heuristic_cjk"


def test_heuristic_count_is_deterministic_for_reordered_dict_keys():
    first = {"b": 2, "a": {"d": 4, "c": 3}}
    second = {"a": {"c": 3, "d": 4}, "b": 2}

    assert HeuristicTokenizer().count(first) == HeuristicTokenizer().count(second)


def test_heuristic_rejects_non_positive_calibration_factor():
    with pytest.raises(ValueError):
        HeuristicTokenizer(calibration_factor=0)

    with pytest.raises(ValueError):
        HeuristicTokenizer(calibration_factor=-0.5)


def test_heuristic_ignores_invalid_calibration_inputs():
    tokenizer = HeuristicTokenizer(calibration_factor=1.25)

    tokenizer.calibrate(reported=0, estimated=10)
    tokenizer.calibrate(reported=10, estimated=0)
    tokenizer.calibrate(reported=-1, estimated=10)
    tokenizer.calibrate(reported=10, estimated=-1)

    assert tokenizer.calibration_factor == 1.25
