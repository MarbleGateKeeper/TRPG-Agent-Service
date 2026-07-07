from pathlib import Path

from trpg_service.stage_sessions.profile_tools import StageProfileTools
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


def test_profile_provider_loads_source_quality_build_reference_bundle(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    prepare_dir = write_stage_profile(source, "prepare-world", "prepare profile")
    for name in (
        "onboarding.md",
        "intake-and-scale.md",
        "revise-and-interject.md",
        "grill-the-author.md",
        "canon-fidelity.md",
        "bundle-and-handoff.md",
        "player-facing-packaging.md",
        "creation-texture.md",
        "bgpkg.md",
        "rule-system.md",
        "rule-package-build.md",
        "worldgen-protocol.md",
        "content-system.md",
        "experience-engine.md",
        "setting-fill.md",
        "theme-filter.md",
        "seed-potential.md",
        "selfrunkit-beats-nodes.md",
        "peak-end.md",
        "surprise.md",
        "simulation-pillar.md",
        "sea-generation.md",
        "contact-arc.md",
        "diversity-engine.md",
        "dramatic-irony.md",
        "mega-campaign.md",
        "side-threads.md",
        "forward-sim.md",
        "author-review-export.md",
    ):
        write_reference(build_dir, name, f"build reference {name}")
    write_reference(build_dir, "not-stage-core.md", "unlisted build reference")
    write_reference(prepare_dir, "session-zero.md", "prepare session reference")

    profile = StageProfileProvider(source).profile_for("build-world")
    index = StageProfileProvider(source).reference_index("build-world")

    assert profile is not None
    assert [entry["name"] for entry in index] == [
        "onboarding.md",
        "intake-and-scale.md",
        "revise-and-interject.md",
        "grill-the-author.md",
        "canon-fidelity.md",
        "bundle-and-handoff.md",
        "player-facing-packaging.md",
        "creation-texture.md",
        "bgpkg.md",
        "rule-system.md",
        "rule-package-build.md",
        "worldgen-protocol.md",
        "content-system.md",
        "experience-engine.md",
        "setting-fill.md",
        "theme-filter.md",
        "seed-potential.md",
        "selfrunkit-beats-nodes.md",
        "peak-end.md",
        "surprise.md",
        "simulation-pillar.md",
        "sea-generation.md",
        "contact-arc.md",
        "diversity-engine.md",
        "dramatic-irony.md",
        "mega-campaign.md",
        "side-threads.md",
        "forward-sim.md",
        "author-review-export.md",
    ]
    assert all(set(entry) == {"name", "firstHeading", "sizeBytes"} for entry in index)
    assert "content" not in index[0]
    assert "not-stage-core.md" not in [entry["name"] for entry in index]


def test_profile_provider_loads_source_quality_prepare_and_run_references(tmp_path):
    source = tmp_path / "source"
    prepare_dir = write_stage_profile(source, "prepare-world", "prepare profile")
    run_dir = write_stage_profile(source, "run-world", "run profile")
    write_reference(prepare_dir, "session-zero.md", "prepare session reference")
    write_reference(prepare_dir, "arrival-texture.md", "prepare texture reference")
    for name in (
        "session-state.md",
        "world-tick-and-sim.md",
        "resolution.md",
        "turn-and-narrate.md",
        "multiplayer.md",
        "canon-injection.md",
    ):
        write_reference(run_dir, name, f"run reference {name}")
    write_reference(run_dir, "not-core.md", "unlisted run reference")

    provider = StageProfileProvider(source)
    prepare_profile = provider.profile_for("prepare-world")
    run_profile = provider.profile_for("run-world")

    assert prepare_profile is not None
    assert [entry["name"] for entry in provider.reference_index("prepare-world")] == [
        "session-zero.md",
        "arrival-texture.md",
    ]
    assert run_profile is not None
    assert [entry["name"] for entry in provider.reference_index("run-world")] == [
        "session-state.md",
        "world-tick-and-sim.md",
        "resolution.md",
        "turn-and-narrate.md",
        "multiplayer.md",
        "canon-injection.md",
    ]
    assert "not-core.md" not in [entry["name"] for entry in provider.reference_index("run-world")]


def test_profile_provider_ignores_missing_allowlisted_references(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    write_reference(build_dir, "canon-fidelity.md", "build canon reference")

    profile = StageProfileProvider(source).profile_for("build-world")

    assert profile is not None
    assert StageProfileProvider(source).reference_index("build-world") == [
        {
            "name": "canon-fidelity.md",
            "firstHeading": "",
            "sizeBytes": len(b"build canon reference"),
        }
    ]


def test_reference_index_lists_names_without_content(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    write_reference(
        build_dir,
        "onboarding.md",
        "# Onboarding\n\nREFERENCE_BODY_SENTINEL",
    )

    index = StageProfileProvider(source).reference_index("build-world")

    assert index == [
        {
            "name": "onboarding.md",
            "firstHeading": "Onboarding",
            "sizeBytes": len(b"# Onboarding\n\nREFERENCE_BODY_SENTINEL"),
        }
    ]
    assert "REFERENCE_BODY_SENTINEL" not in str(index)


def test_read_reference_enforces_allowlist(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    write_reference(build_dir, "onboarding.md", "onboarding body")
    write_reference(build_dir, "not-stage-core.md", "unlisted body")
    (source / "skills" / "build-world" / "secret.md").write_text(
        "secret body",
        encoding="utf-8",
    )

    provider = StageProfileProvider(source)

    assert provider.read_reference("build-world", "onboarding.md") == "onboarding body"
    assert provider.read_reference("build-world", "../../secret.md") is None
    assert provider.read_reference("build-world", "not-stage-core.md") is None


def test_read_stage_reference_pages_long_references(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    body = "A" * 20000
    write_reference(build_dir, "onboarding.md", body)
    tools = StageProfileTools(StageProfileProvider(source))
    workspace = {"_runtimeContext": {"stage": "build-world"}}

    first = tools.read_stage_reference({"name": "onboarding.md"}, workspace)
    rest = tools.read_stage_reference(
        {"name": "onboarding.md", "offset": 16000},
        workspace,
    )

    assert first["ok"] is True
    assert first["content"] == body[:16000]
    assert first["offset"] == 0
    assert first["totalChars"] == len(body)
    assert first["truncated"] is True
    assert "offset" in first["hint"]
    assert "16000" in first["hint"]
    assert rest["ok"] is True
    assert rest["content"] == body[16000:]
    assert rest["offset"] == 16000
    assert rest["totalChars"] == len(body)
    assert rest["truncated"] is False
