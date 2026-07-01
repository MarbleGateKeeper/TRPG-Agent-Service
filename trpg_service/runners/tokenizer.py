from __future__ import annotations

import json
import os
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, Protocol

try:  # optional dependency; degrade gracefully if absent
    import tiktoken as _tiktoken
except ImportError:  # pragma: no cover - exercised by the tiktoken-absent test
    _tiktoken = None

_CJK_TOKENS_PER_CHAR = 1.6
_ASCII_CHARS_PER_TOKEN = 4.0
_MIN_CALIBRATION_RATIO = 0.5
_MAX_CALIBRATION_RATIO = 2.0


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
    return json.dumps(
        _to_json_safe(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _to_json_safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if hasattr(value, "to_json_dict") and callable(value.to_json_dict):
        return _to_json_safe(value.to_json_dict())
    if is_dataclass(value):
        return {
            item.name: _to_json_safe(getattr(value, item.name))
            for item in fields(value)
        }
    if isinstance(value, Mapping):
        safe_dict: dict[str, Any] = {}
        for raw_key, raw_value in sorted(
            value.items(),
            key=lambda item: (str(item[0]), type(item[0]).__name__, repr(item[0])),
        ):
            key = _deduplicated_key(str(raw_key), existing_keys=safe_dict.keys())
            safe_dict[key] = _to_json_safe(raw_value)
        return safe_dict
    if isinstance(value, tuple | list):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, set | frozenset):
        return [_to_json_safe(item) for item in sorted(value, key=repr)]
    return str(value)


def _deduplicated_key(base_key: str, *, existing_keys) -> str:
    existing = set(existing_keys)
    if base_key not in existing:
        return base_key
    suffix = 2
    candidate = f"{base_key}-{suffix}"
    while candidate in existing:
        suffix += 1
        candidate = f"{base_key}-{suffix}"
    return candidate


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
        if calibration_factor <= 0:
            raise ValueError("calibration_factor must be greater than 0")
        self._calibration_factor = calibration_factor

    @property
    def calibration_factor(self) -> float:
        return self._calibration_factor

    def calibrate(self, *, reported: int, estimated: int) -> None:
        if (
            isinstance(reported, bool)
            or isinstance(estimated, bool)
            or not isinstance(reported, int)
            or not isinstance(estimated, int)
            or reported <= 0
            or estimated <= 0
        ):
            return
        raw = reported / estimated
        if not (_MIN_CALIBRATION_RATIO <= raw <= _MAX_CALIBRATION_RATIO):
            return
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


class ProviderTokenizer:
    def __init__(self, provider: Any, calibration_factor: float = 1.0):
        self._provider = provider
        self._heuristic = HeuristicTokenizer(calibration_factor)

    @property
    def calibration_factor(self) -> float:
        return self._heuristic.calibration_factor

    def calibrate(self, *, reported: int, estimated: int) -> None:
        self._heuristic.calibrate(reported=reported, estimated=estimated)

    def count(self, value: Any) -> TokenCount:
        counter = getattr(self._provider, "count_tokens", None)
        if callable(counter):
            try:
                tokens = int(counter(_stable_text(value)))
            except Exception:
                tokens = 0
            if tokens > 0:
                base = self._heuristic.count(value)
                return TokenCount(
                    tokens=tokens,
                    method="provider_count",
                    calibration_factor=self.calibration_factor,
                    cjk_chars=base.cjk_chars,
                    ascii_chars=base.ascii_chars,
                )
        return self._heuristic.count(value)
