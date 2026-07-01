import json

from trpg_service.runners.tokenizer import HeuristicTokenizer, TokenCount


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
