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

    assert profile is not None
    paths = [ref.path for ref in profile.references]
    assert paths == [
        f"skills/build-world/references/{name}"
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
        )
    ]
    assert "unlisted build reference" not in "\n".join(ref.content for ref in profile.references)
    assert "prepare session reference" not in "\n".join(ref.content for ref in profile.references)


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
    assert [ref.path for ref in prepare_profile.references] == [
        "skills/prepare-world/references/session-zero.md",
        "skills/prepare-world/references/arrival-texture.md",
    ]
    assert run_profile is not None
    assert [ref.path for ref in run_profile.references] == [
        "skills/run-world/references/session-state.md",
        "skills/run-world/references/world-tick-and-sim.md",
        "skills/run-world/references/resolution.md",
        "skills/run-world/references/turn-and-narrate.md",
        "skills/run-world/references/multiplayer.md",
        "skills/run-world/references/canon-injection.md",
    ]
    assert "unlisted run reference" not in "\n".join(ref.content for ref in run_profile.references)


def test_profile_provider_ignores_missing_allowlisted_references(tmp_path):
    source = tmp_path / "source"
    build_dir = write_stage_profile(source, "build-world", "build profile")
    write_reference(build_dir, "canon-fidelity.md", "build canon reference")

    profile = StageProfileProvider(source).profile_for("build-world")

    assert profile is not None
    assert [ref.path for ref in profile.references] == [
        "skills/build-world/references/canon-fidelity.md",
    ]
