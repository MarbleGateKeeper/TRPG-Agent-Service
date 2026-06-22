import tomllib
from pathlib import Path


def test_runtime_dependencies_cover_source_engine_bridge():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    dependencies = {
        dependency.split(">", 1)[0].split("=", 1)[0].strip()
        for dependency in pyproject["project"]["dependencies"]
    }

    assert "jsonschema" in dependencies
    assert "referencing" in dependencies


def test_setuptools_package_discovery_excludes_runtime_data_dirs():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["tool"]["setuptools"]["packages"]["find"]["include"] == [
        "trpg_service*"
    ]
