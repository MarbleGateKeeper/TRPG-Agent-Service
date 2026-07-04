import ast
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
HANDOFF_WRITER_FILES = [
    REPO_ROOT / "trpg_service/stage_sessions/build_bundle_writer.py",
    REPO_ROOT / "trpg_service/stage_sessions/prepare_bundle_tools.py",
    REPO_ROOT / "trpg_service/storage/run_artifacts.py",
]


def test_new_stage_handoff_writers_do_not_write_legacy_manifest_root():
    offenders: list[str] = []
    for path in HANDOFF_WRITER_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        module_constants = _module_string_constants(tree)
        for call in _writestr_calls(tree):
            if not call.args:
                continue
            first_arg = call.args[0]
            if _resolved_string(first_arg, module_constants) == "manifest.json":
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{call.lineno}")

    assert offenders == []


def test_new_stage_handoff_writers_do_not_persist_run_json_files():
    offenders: list[str] = []
    for path in HANDOFF_WRITER_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if ".run.json" in node.value:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")

    assert offenders == []


def test_new_stage_handoff_writers_use_v2_artifact_packages_without_v1_root_docs():
    source_by_path = {
        path: path.read_text(encoding="utf-8")
        for path in HANDOFF_WRITER_FILES
    }

    for path in HANDOFF_WRITER_FILES:
        assert "ArtifactPackageWriter" in source_by_path[path], path
    assert "artifact.json" not in source_by_path[
        REPO_ROOT / "trpg_service/storage/run_artifacts.py"
    ]


def _module_string_constants(tree: ast.AST) -> dict[str, str]:
    constants: dict[str, str] = {}
    for node in getattr(tree, "body", []):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = _literal_string(node.value)
        if value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                constants[target.id] = value
    return constants


def _writestr_calls(tree: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Attribute) and function.attr == "writestr":
            calls.append(node)
    return calls


def _resolved_string(node: ast.AST, constants: dict[str, str]) -> str | None:
    literal = _literal_string(node)
    if literal is not None:
        return literal
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _literal_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None
