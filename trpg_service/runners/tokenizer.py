from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from typing import Any, Protocol

try:  # optional dependency; degrade gracefully if absent
    import tiktoken as _tiktoken
except ImportError:  # pragma: no cover - exercised by the tiktoken-absent test
    _tiktoken = None

_CJK_TOKENS_PER_CHAR = 1.6
_ASCII_CHARS_PER_TOKEN = 4.0


@dataclass(frozen=True)
class TokenCount:
    tokens: int
    method: str
    calibration_factor: float = 1.0
    cjk_chars: int = 0
    ascii_chars: int = 0

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "tokens": self.tokens,
            "method": self.method,
            "calibrationFactor": round(self.calibration_factor, 4),
            "cjkChars": self.cjk_chars,
            "asciiChars": self.ascii_chars,
        }


class Tokenizer(Protocol):
    def count(self, value: Any) -> TokenCount: ...


def _stable_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _is_cjk(char: str) -> bool:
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


class HeuristicTokenizer:
    method_name = "heuristic_cjk"

    def __init__(self, calibration_factor: float = 1.0):
        self._calibration_factor = calibration_factor

    @property
    def calibration_factor(self) -> float:
        return self._calibration_factor

    def calibrate(self, *, reported: int, estimated: int) -> None:
        if reported > 0 and estimated > 0:
            raw = reported / estimated
            self._calibration_factor = round(
                (self._calibration_factor + raw) / 2.0, 4
            )

    def count(self, value: Any) -> TokenCount:
        text = _stable_text(value)
        cjk_chars = 0
        ascii_chars = 0
        for char in text:
            if _is_cjk(char):
                cjk_chars += 1
            else:
                ascii_chars += 1
        raw = cjk_chars * _CJK_TOKENS_PER_CHAR + ascii_chars / _ASCII_CHARS_PER_TOKEN
        tokens = max(1, round(raw * self._calibration_factor))
        return TokenCount(
            tokens=tokens,
            method=self.method_name,
            calibration_factor=self._calibration_factor,
            cjk_chars=cjk_chars,
            ascii_chars=ascii_chars,
        )
