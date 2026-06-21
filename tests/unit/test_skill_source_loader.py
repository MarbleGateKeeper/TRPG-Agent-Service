from pathlib import Path

import pytest

from trpg_service.skill_source.loader import SkillSourceError, SkillSourceLoader


def make_source_root(root: Path) -> Path:
    (root / "skills" / "build-world").mkdir(parents=True)
    (root / "skills" / "prepare-world").mkdir(parents=True)
    (root / "skills" / "run-world").mkdir(parents=True)
    (root / "schemas").mkdir()
    (root / "engine").mkdir()
    (root / "skills" / "build-world" / "SKILL.md").write_text("build", encoding="utf-8")
    (root / "skills" / "prepare-world" / "SKILL.md").write_text(
        "prepare", encoding="utf-8"
    )
    (root / "skills" / "run-world" / "SKILL.md").write_text("run", encoding="utf-8")
    (root / "engine" / "validate.py").write_text("print('validate')", encoding="utf-8")
    (root / "engine" / "bundle.py").write_text("print('bundle')", encoding="utf-8")
    return root


def test_loader_validates_expected_source_layout(tmp_path):
    source = make_source_root(tmp_path / "source")
    loader = SkillSourceLoader(source)

    snapshot = loader.create_snapshot()

    assert snapshot.root_path == source
    assert "skills/build-world/SKILL.md" in snapshot.file_hashes
    assert "engine/validate.py" in snapshot.file_hashes


def test_loader_rejects_missing_layout(tmp_path):
    with pytest.raises(SkillSourceError, match="missing required path"):
        SkillSourceLoader(tmp_path / "missing").create_snapshot()


def test_loader_rejects_write_targets_under_source(tmp_path):
    source = make_source_root(tmp_path / "source")
    loader = SkillSourceLoader(source)

    with pytest.raises(SkillSourceError, match="refusing to write"):
        loader.assert_not_under_source(source / "run" / "x.run.json")
