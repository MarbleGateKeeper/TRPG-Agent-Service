from __future__ import annotations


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
