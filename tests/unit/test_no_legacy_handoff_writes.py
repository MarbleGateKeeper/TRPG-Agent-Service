from pathlib import Path


def test_new_stage_handoff_writers_do_not_write_legacy_manifest_root():
    files = [
        Path("trpg_service/stage_sessions/build_bundle_writer.py"),
        Path("trpg_service/stage_sessions/prepare_bundle_tools.py"),
        Path("trpg_service/storage/run_artifacts.py"),
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)

    assert 'writestr("manifest.json"' not in combined
    assert "artifact.json" in combined
