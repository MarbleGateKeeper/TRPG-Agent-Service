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


def test_runtime_dependency_pins_sqlite_vec_without_numpy():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    dependencies = pyproject["project"]["dependencies"]

    assert "sqlite-vec==0.1.9" in dependencies
    assert not any(dependency.split("=", 1)[0] == "numpy" for dependency in dependencies)


def test_setuptools_package_discovery_excludes_runtime_data_dirs():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["tool"]["setuptools"]["packages"]["find"]["include"] == [
        "trpg_service*"
    ]
