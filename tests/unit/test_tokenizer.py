import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pytest

import trpg_service.runners.tokenizer as tokenizer_module
from trpg_service.runners.tokenizer import HeuristicTokenizer, TokenCount


@dataclass(frozen=True)
class _DataclassPayload:
    label: str
    count: int


class _JsonPayload:
    def to_json_dict(self):
        return {"kind": "json-payload", "enabled": True}


class _CountingProvider:
    def count_tokens(self, text: str) -> int:
        return 999


class _InvalidCountingProvider:
    def count_tokens(self, text: str) -> int:
        return 0


class _FailingCountingProvider:
    def count_tokens(self, text: str) -> int:
        raise RuntimeError("count endpoint down")


def _legacy_is_cjk_by_name(char: str) -> bool:
    if char in "，。、；：？！「」『』（）【】《》—…":
        return True
    name = unicodedata.name(char, "")
    return (
        "CJK" in name
        or "FULLWIDTH" in name
        or "HIRAGANA" in name
        or "KATAKANA" in name
        or "HANGUL" in name
    )


def test_heuristic_cjk_ranges_match_legacy_name_detector(monkeypatch):
    sample = (
        "ASCII a1 "
        "一㐀ぁア가ᄀ"
        "．［］｛｝＃"
        "，。、；：？！「」『』（）【】《》—…"
    )
    expected_cjk_chars = sum(1 for char in sample if _legacy_is_cjk_by_name(char))
    expected_ascii_chars = len(sample) - expected_cjk_chars

    if hasattr(tokenizer_module, "unicodedata"):
        monkeypatch.setattr(
            tokenizer_module.unicodedata,
            "name",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("hot path should not call unicodedata.name")
            ),
        )

    result = HeuristicTokenizer().count(sample)

    assert result.cjk_chars == expected_cjk_chars
    assert result.ascii_chars == expected_ascii_chars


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


def test_heuristic_ignores_bool_calibration_inputs():
    tokenizer = HeuristicTokenizer(calibration_factor=1.25)

    tokenizer.calibrate(reported=True, estimated=10)
    tokenizer.calibrate(reported=10, estimated=True)
    tokenizer.calibrate(reported=False, estimated=10)
    tokenizer.calibrate(reported=10, estimated=False)

    assert tokenizer.calibration_factor == 1.25


def test_heuristic_ignores_extreme_calibration_ratios():
    tokenizer = HeuristicTokenizer(calibration_factor=1.25)

    tokenizer.calibrate(reported=1000, estimated=10)
    tokenizer.calibrate(reported=10, estimated=1000)

    assert tokenizer.calibration_factor == 1.25


def test_provider_tokenizer_prefers_provider_count():
    from trpg_service.runners.tokenizer import ProviderTokenizer

    result = ProviderTokenizer(_CountingProvider()).count("anything")

    assert result.tokens == 999
    assert result.method == "provider_count"


def test_provider_tokenizer_falls_back_to_heuristic():
    from trpg_service.runners.tokenizer import ProviderTokenizer

    result = ProviderTokenizer(object()).count("守望者")

    assert result.method == "heuristic_cjk"


def test_provider_tokenizer_falls_back_for_invalid_provider_count():
    from trpg_service.runners.tokenizer import ProviderTokenizer

    result = ProviderTokenizer(_InvalidCountingProvider()).count("守望者")

    assert result.method == "heuristic_cjk"


def test_provider_tokenizer_falls_back_when_provider_count_raises():
    from trpg_service.runners.tokenizer import ProviderTokenizer

    result = ProviderTokenizer(_FailingCountingProvider()).count("守望者")

    assert result.method == "heuristic_cjk"


def test_calibration_moves_toward_reported_usage():
    tokenizer = HeuristicTokenizer()
    before = tokenizer.count("守望者的钟声").tokens

    tokenizer.calibrate(reported=before * 2, estimated=before)
    after = tokenizer.count("守望者的钟声").tokens

    assert tokenizer.calibration_factor > 1.0
    assert after > before
