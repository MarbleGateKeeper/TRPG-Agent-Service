from hashlib import sha256
from pathlib import Path

from trpg_service.stage_sessions.profiles import StageProfileProvider


def write_stage_profile(root: Path, stage: str, body: str) -> Path:
    stage_dir = root / "skills" / stage
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "SKILL.md").write_text(body, encoding="utf-8")
    return stage_dir


def write_reference(stage_dir: Path, name: str, body: str) -> None:
    reference_dir = stage_dir / "references"
    reference_dir.mkdir(parents=True, exist_ok=True)
    (reference_dir / name).write_text(body, encoding="utf-8")


def test_profile_provider_loads_only_allowlisted_build_references(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    prepare_dir = write_stage_profile(source, "prepare-world", "prepare profile")
    write_reference(build_dir, "worldgen-protocol.md", "build worldgen reference")
    write_reference(build_dir, "canon-fidelity.md", "build canon reference")
    write_reference(build_dir, "creation-texture.md", "unlisted build reference")
    write_reference(prepare_dir, "session-zero.md", "prepare session reference")

    profile = StageProfileProvider(source).profile_for("build-world")

    assert profile is not None
    assert [(ref.path, ref.sha256, ref.content) for ref in profile.references] == [
        (
            "skills/build-world/references/worldgen-protocol.md",
            sha256("build worldgen reference".encode("utf-8")).hexdigest(),
            "build worldgen reference",
        ),
        (
            "skills/build-world/references/canon-fidelity.md",
            sha256("build canon reference".encode("utf-8")).hexdigest(),
            "build canon reference",
        ),
    ]


def test_profile_provider_loads_only_allowlisted_prepare_and_run_references(tmp_path):
    source = tmp_path / "source"
    prepare_dir = write_stage_profile(source, "prepare-world", "prepare profile")
    run_dir = write_stage_profile(source, "run-world", "run profile")
    write_reference(prepare_dir, "session-zero.md", "prepare session reference")
    write_reference(prepare_dir, "arrival-texture.md", "prepare texture reference")
    write_reference(run_dir, "session-state.md", "run state reference")
    write_reference(run_dir, "turn-and-narrate.md", "unlisted run reference")

    provider = StageProfileProvider(source)
    prepare_profile = provider.profile_for("prepare-world")
    run_profile = provider.profile_for("run-world")

    assert prepare_profile is not None
    assert [ref.path for ref in prepare_profile.references] == [
        "skills/prepare-world/references/session-zero.md",
        "skills/prepare-world/references/arrival-texture.md",
    ]
    assert [ref.content for ref in prepare_profile.references] == [
        "prepare session reference",
        "prepare texture reference",
    ]
    assert run_profile is not None
    assert [ref.path for ref in run_profile.references] == [
        "skills/run-world/references/session-state.md",
    ]
    assert [ref.content for ref in run_profile.references] == ["run state reference"]


def test_profile_provider_ignores_missing_allowlisted_references(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    write_reference(build_dir, "canon-fidelity.md", "build canon reference")

    profile = StageProfileProvider(source).profile_for("build-world")

    assert profile is not None
    assert [ref.path for ref in profile.references] == [
        "skills/build-world/references/canon-fidelity.md",
    ]
