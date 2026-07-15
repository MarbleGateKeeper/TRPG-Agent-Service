from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath


@dataclass(frozen=True)
class RegistryDocuments:
    content_schema: str
    vocab: str | None


@dataclass(frozen=True)
class ContentRegistry:
    types: dict
    vocab: dict


class ContentRegistryError(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


_NO_VOCAB = object()


def resolve_sibling_path(base_document: str, sibling) -> str | None:
    if not isinstance(sibling, str) or not sibling or "\\" in sibling:
        return None
    if PureWindowsPath(sibling).drive:
        return None
    if any(part in {"", ".", ".."} for part in sibling.split("/")):
        return None
    relative = PurePosixPath(sibling)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    if not isinstance(base_document, str) or not base_document or "\\" in base_document:
        return None
    if PureWindowsPath(base_document).drive:
        return None
    if any(part in {"", ".", ".."} for part in base_document.split("/")):
        return None
    base = PurePosixPath(base_document)
    if base.is_absolute() or any(part in {"", ".", ".."} for part in base.parts):
        return None
    parent = base.parent
    resolved = relative if str(parent) == "." else parent / relative
    if any(part in {"", ".", ".."} for part in resolved.parts):
        return None
    return resolved.as_posix()


def registry_documents(manifest_document: str, manifest) -> RegistryDocuments:
    if not isinstance(manifest, dict):
        raise ContentRegistryError("rule_manifest_invalid")
    content_schema = resolve_sibling_path(
        manifest_document,
        manifest.get("contentSchema"),
    )
    if content_schema is None:
        raise ContentRegistryError("content_schema_path_invalid")
    vocab = None
    if "vocab" in manifest:
        vocab = resolve_sibling_path(manifest_document, manifest.get("vocab"))
        if vocab is None:
            raise ContentRegistryError("vocab_path_invalid")
    return RegistryDocuments(content_schema=content_schema, vocab=vocab)


def build_registry(content_schema, vocab=_NO_VOCAB) -> ContentRegistry:
    if content_schema is None:
        raise ContentRegistryError("content_schema_missing")
    if not isinstance(content_schema, dict) or not isinstance(
        content_schema.get("types"),
        dict,
    ):
        raise ContentRegistryError("content_schema_invalid")
    if vocab is _NO_VOCAB:
        vocab = {}
    if not isinstance(vocab, dict):
        raise ContentRegistryError("vocab_invalid")
    return ContentRegistry(types=content_schema["types"], vocab=vocab)


def declaration_for_type(registry: ContentRegistry, content_type) -> dict | None:
    if not isinstance(content_type, str) or content_type not in registry.types:
        return None
    declaration = registry.types[content_type]
    if not isinstance(declaration, dict):
        raise ContentRegistryError("content_type_declaration_invalid")
    return declaration


def validate_declared_item(item: dict, declaration: dict, vocab: dict) -> list[str]:
    if not _declaration_structure_is_valid(declaration, vocab):
        raise ContentRegistryError("content_type_declaration_invalid")
    shape = declaration.get("shape") or {}
    vocab_refs = declaration.get("vocabRefs") or []
    return [
        *check_shape(item, shape),
        *check_vocab_refs(item, vocab_refs, vocab),
    ]


def check_shape(item: dict, shape: dict) -> list[str]:
    errors: list[str] = []
    for required_field in shape.get("required") or []:
        if isinstance(required_field, str) and required_field not in item:
            errors.append(f"missing required field {required_field}")
    type_map = {
        "integer": int,
        "number": (int, float),
        "string": str,
        "array": list,
        "object": dict,
        "boolean": bool,
    }
    for field_name, spec in (shape.get("fields") or {}).items():
        if not isinstance(spec, dict) or field_name not in item:
            continue
        value = item[field_name]
        expected_type = spec.get("type")
        if expected_type == "integer" and isinstance(value, bool):
            errors.append(f"{field_name} must be integer")
            continue
        if expected_type in type_map and not isinstance(value, type_map[expected_type]):
            errors.append(f"{field_name} must be {expected_type}")
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "min" in spec and value < spec["min"]:
                errors.append(f"{field_name}={value} is below minimum {spec['min']}")
            if "max" in spec and value > spec["max"]:
                errors.append(f"{field_name}={value} exceeds maximum {spec['max']}")
        if isinstance(value, list) and "minItems" in spec and len(value) < spec["minItems"]:
            errors.append(f"{field_name} must contain at least {spec['minItems']} item(s)")
    return errors


def check_vocab_refs(item: dict, vocab_refs: list, vocab: dict) -> list[str]:
    errors: list[str] = []
    for ref in vocab_refs:
        if not isinstance(ref, dict):
            continue
        path = ref.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        keys_mode = "keysIn" in ref
        vocab_name = ref.get("keysIn") if keys_mode else ref.get("vocab")
        allowed = vocab.get(vocab_name)
        if not isinstance(allowed, list):
            errors.append(f"vocabRefs points at missing vocab list {vocab_name}")
            continue
        for value, context in resolve_path(item, path):
            if not when_ok(ref.get("when"), context):
                continue
            if keys_mode:
                if isinstance(value, dict):
                    for key in value:
                        if key not in allowed:
                            errors.append(f"{path} key {key!r} is not in {vocab_name}")
                continue
            if value is not None and value not in allowed:
                errors.append(f"{path}={value!r} is not in {vocab_name}")
    return errors


def resolve_path(item: dict, path: str) -> list[tuple[object, dict]]:
    results: list[tuple[object, dict]] = []

    def walk(node, segments):
        if not segments or not isinstance(node, dict):
            return
        segment, rest = segments[0], segments[1:]
        array_mode = segment.endswith("[]")
        value = node.get(segment[:-2] if array_mode else segment)
        if array_mode:
            if isinstance(value, list):
                for child in value:
                    if rest:
                        walk(child, rest)
                    else:
                        results.append((child, node))
            return
        if rest:
            walk(value, rest)
            return
        results.append((value, node))

    walk(item, path.split("."))
    return results


def when_ok(when, context: dict) -> bool:
    if not isinstance(when, str) or not when.strip():
        return True
    if "==" not in when:
        return True
    key, _, expected = when.partition("==")
    return str(context.get(key.strip())) == expected.strip()


_SUPPORTED_FIELD_TYPES = frozenset({"integer", "number", "string", "array", "object", "boolean"})


def _declaration_structure_is_valid(declaration: dict, vocab: dict) -> bool:
    shape = declaration.get("shape", {})
    if not isinstance(shape, dict):
        return False

    required = shape.get("required", [])
    if not isinstance(required, list) or not all(isinstance(field, str) for field in required):
        return False

    fields = shape.get("fields", {})
    if not isinstance(fields, dict):
        return False
    for field_name, spec in fields.items():
        if not isinstance(field_name, str) or not isinstance(spec, dict):
            return False
        field_type = spec.get("type")
        if "type" in spec and (
            not isinstance(field_type, str) or field_type not in _SUPPORTED_FIELD_TYPES
        ):
            return False
        for bound in ("min", "max"):
            if bound in spec and (
                isinstance(spec[bound], bool) or not isinstance(spec[bound], (int, float))
            ):
                return False
        if "minItems" in spec and (
            isinstance(spec["minItems"], bool)
            or not isinstance(spec["minItems"], int)
            or spec["minItems"] < 0
        ):
            return False

    vocab_refs = declaration.get("vocabRefs", [])
    if not isinstance(vocab_refs, list):
        return False
    for ref in vocab_refs:
        if not isinstance(ref, dict):
            return False
        path = ref.get("path")
        if not isinstance(path, str) or not path.strip():
            return False
        selectors = [key for key in ("vocab", "keysIn") if key in ref]
        if len(selectors) != 1:
            return False
        vocab_name = ref[selectors[0]]
        if not isinstance(vocab_name, str) or not vocab_name.strip():
            return False
        if "when" in ref and not isinstance(ref["when"], str):
            return False
        if not isinstance(vocab.get(vocab_name), list):
            return False
    return True
