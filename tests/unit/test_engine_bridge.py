from pathlib import Path

from trpg_service.engine_bridge.validate import ValidationBridge


def write_fake_engine(root: Path) -> None:
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "validate.py").write_text(
        "import sys\n"
        "print('validate called:' + ' '.join(sys.argv[1:]))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )


def test_validation_bridge_invokes_source_validate(tmp_path):
    source = tmp_path / "source"
    write_fake_engine(source)
    target = tmp_path / "demo.run.json"
    target.write_text("{}", encoding="utf-8")

    result = ValidationBridge(source).validate(target)

    assert result.ok is True
    assert "validate called:" in result.stdout
    assert str(target) in result.stdout
