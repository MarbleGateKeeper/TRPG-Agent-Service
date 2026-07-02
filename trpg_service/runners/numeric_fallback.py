from __future__ import annotations

from dataclasses import dataclass
import hashlib
import random
import re


MAX_DICE_COUNT = 100
MAX_DICE_SIDES = 1000
DEFAULT_ROUTING_REASON = "no_rule_package_governs_path"

_DICE_RE = re.compile(r"^\s*(?:(?P<count>\d+))?d(?P<sides>\d+)(?P<modifier>[+-]\d+)?\s*$")
_UNIFORM_RE = re.compile(r"^\s*uniform\(\s*(?P<low>[+-]?\d+)\s*,\s*(?P<high>[+-]?\d+)\s*\)\s*$")


@dataclass(frozen=True)
class SeedMaterial:
    run_id: str
    turn_seq: int
    edit_path: str
    nonce_index: int

    def digest(self, expression: str) -> str:
        parts = (
            self.run_id,
            str(self.turn_seq),
            self.edit_path,
            expression,
            str(self.nonce_index),
        )
        payload = "\0".join(parts).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def to_trace(self) -> dict:
        return {
            "runId": self.run_id,
            "turnSeq": self.turn_seq,
            "editPath": self.edit_path,
            "nonceIndex": self.nonce_index,
        }


@dataclass(frozen=True)
class NumericFallbackResult:
    status: str
    edit_path: str
    expression: str
    seed: str
    seed_material: SeedMaterial
    result: int | None
    rolls: tuple[int, ...] = ()
    routing_reason: str = DEFAULT_ROUTING_REASON

    def to_trace(self) -> dict:
        return {
            "status": self.status,
            "editPath": self.edit_path,
            "expression": self.expression,
            "seed": self.seed,
            "seedMaterial": self.seed_material.to_trace(),
            "result": self.result,
            "rolls": list(self.rolls),
            "routingReason": self.routing_reason,
        }


def is_numeric_fallback_expression(expression: object) -> bool:
    if not isinstance(expression, str):
        return False
    return _parse_dice(expression) is not None or _parse_uniform(expression) is not None


def resolve_numeric(
    expression: object,
    seed_material: SeedMaterial,
    routing_reason: str = DEFAULT_ROUTING_REASON,
) -> NumericFallbackResult:
    if not isinstance(expression, str):
        expression = ""

    seed_hex = seed_material.digest(expression)
    seed = f"sha256:{seed_hex}:{seed_material.nonce_index}"

    def _rejected() -> NumericFallbackResult:
        return NumericFallbackResult(
            status="fallback-rejected",
            edit_path=seed_material.edit_path,
            expression=expression,
            seed=seed,
            seed_material=seed_material,
            result=None,
            rolls=(),
            routing_reason=routing_reason,
        )

    rng = random.Random(int(seed_hex, 16))
    dice = _parse_dice(expression)
    if dice is not None:
        count, sides, modifier = dice
        if count < 1 or count > MAX_DICE_COUNT:
            return _rejected()
        if sides < 1 or sides > MAX_DICE_SIDES:
            return _rejected()
        rolls = tuple(rng.randint(1, sides) for _ in range(count))
        return NumericFallbackResult(
            status="fallback-resolved",
            edit_path=seed_material.edit_path,
            expression=expression,
            seed=seed,
            seed_material=seed_material,
            result=sum(rolls) + modifier,
            rolls=rolls,
            routing_reason=routing_reason,
        )

    uniform = _parse_uniform(expression)
    if uniform is not None:
        low, high = uniform
        if low > high:
            return _rejected()
        return NumericFallbackResult(
            status="fallback-resolved",
            edit_path=seed_material.edit_path,
            expression=expression,
            seed=seed,
            seed_material=seed_material,
            result=rng.randint(low, high),
            rolls=(),
            routing_reason=routing_reason,
        )

    return _rejected()


def _parse_dice(expression: str) -> tuple[int, int, int] | None:
    match = _DICE_RE.match(expression)
    if match is None:
        return None
    count = _parse_int_token(match.group("count") or "1")
    sides = _parse_int_token(match.group("sides"))
    modifier = _parse_int_token(match.group("modifier") or "0")
    if count is None or sides is None or modifier is None:
        return None
    return count, sides, modifier


def _parse_uniform(expression: str) -> tuple[int, int] | None:
    match = _UNIFORM_RE.match(expression)
    if match is None:
        return None
    low = _parse_int_token(match.group("low"))
    high = _parse_int_token(match.group("high"))
    if low is None or high is None:
        return None
    return low, high


def _parse_int_token(value: str, *, max_digits: int = 12) -> int | None:
    if len(value.lstrip("+-")) > max_digits:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None
