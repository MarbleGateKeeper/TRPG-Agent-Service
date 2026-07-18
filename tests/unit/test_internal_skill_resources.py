from hashlib import sha256
from inspect import signature
from pathlib import Path

from trpg_service.config import Settings
from trpg_service.diagnostics import build_diagnostics_report
from trpg_service.stage_sessions.profiles import StageProfileProvider

ROOT = Path(__file__).resolve().parents[2]
SERVICE_ROOT = ROOT / "trpg_service"


def _sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _text_sha256(path: Path) -> str:
    return sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def test_vendored_engine_and_schema_resources_match_source_bytes():
    expected = {
        "engine/__init__.py": "8f78399dc29fea6e80dc74c7c0e0fb9003e34a1aad4573d9e9f53ff4c840c3ca",
        "engine/validate.py": "7bb4fd27d85c36c78d7ab130851d30b13758aa3b757fed5bae606968efd7890a",
        "engine/verify_bundle.py": "110a3da62dfce00d593a5659f4eb936187de9206e323b45371950dc3c3cc8846",
        "engine/bundle.py": "f1454df02c2068f35dbeabbb79b0c675a135ae1d38b1b4bf2f946ecf9b680df7",
        "engine/state_io.py": "cbc98b95c1f335a0191a270e72f20fa22411c1af009297cf8eeff6d4203306fa",
        "schemas/background-package.schema.json": "7fb18ee1fb5a8f170b5f593a5ef86fc3b71b0b23ba2097ac3c06c19684200342",
        "schemas/bundle-manifest.schema.json": "aa152d9ea4825d62a41458dcf78cd8b7a30a565a7cc709e40901e8ccb5bc3cb0",
        "schemas/campaign.schema.json": "86ca2412644119c16efe8bafb905cd41844ef5b98317ed314f55f720307879c7",
        "schemas/resolution.schema.json": "579e5cd72ecbe2698d8834da1b15ce77eb581858bfda64f0f848d2b653a5a5c3",
        "schemas/rule-engine.schema.json": "2a4ea382019189819479eb95903a6565701ab65ec9b89071ae6180b1bd3f14d5",
        "schemas/run-state.schema.json": "55cee8a7aa64d9dd3e7e984b824611e45df725afa9a8890d1b118334f7d1633b",
        "schemas/scenario.schema.json": "7a9b80ad1c4016e06cf6d77e879f77ec8db599199e1f3f37ab33472c05d15c9f",
        "schemas/segment-shard.schema.json": "7732791a05d3e2335442b5d18049e3865f4f0ba0f2a2b07faad73553035d04a6",
        "schemas/session.schema.json": "1781b394ae6f4da3bd43b9354663b0c28719da48b37b13cdf5e0f88efb30cec1",
        "schemas/world-model.schema.json": "f71af95cbc115f0d872423ef7149d4f8c85acba1d437b8183b9f3d42e315c334",
    }

    assert {name: _sha256(SERVICE_ROOT / name) for name in expected} == expected


def test_stage_profiles_default_to_vendored_resources():
    parameter = signature(StageProfileProvider).parameters["skill_source_root"]
    assert parameter.default is None

    provider = StageProfileProvider()
    build = provider.profile_for("build-world")
    run = provider.profile_for("run-world")

    assert build is not None
    assert build.path == "skills/build-world/SKILL.md"
    assert build.sha256 == "8a677af9daba82c8764dbd284897ab8c4ff35325d65a4cd3ae28a15afd696fe0"
    assert run is not None
    assert run.path == "skills/run-world/SKILL.md"
    assert run.sha256 == "7ce80f7a6e8b285c78e126fce9400a2b3eaf72a666faa24f3ed21479ec9f3905"
    assert _text_sha256(
        SERVICE_ROOT
        / "stage_sessions/profile_resources/skills/build-world/SKILL.md"
    ) == build.sha256
    assert _text_sha256(
        SERVICE_ROOT
        / "stage_sessions/profile_resources/skills/run-world/SKILL.md"
    ) == run.sha256
    assert len(provider.reference_index("build-world")) == 29
    assert len(provider.reference_index("run-world")) == 6


def test_runtime_configuration_and_diagnostics_have_no_external_skill_source(tmp_path):
    assert "trpg_skill_source" not in Settings.model_fields

    report = build_diagnostics_report(
        Settings(
            _env_file=None,
            trpg_db_url=f"sqlite:///{tmp_path / 'diagnostics.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            model_provider="fake",
        )
    )

    assert "skillSource" not in report["checks"]


def test_runtime_and_operator_docs_do_not_reference_external_skill_source():
    scanned = [
        *SERVICE_ROOT.rglob("*.py"),
        ROOT / ".env.example",
        ROOT / "README.md",
        ROOT / "docs/current-scope.md",
    ]
    for path in scanned:
        text = path.read_text(encoding="utf-8")
        assert "trpg_skill_source" not in text, path
        assert "TRPG_SKILL_SOURCE" not in text, path
        assert "SkillSourceLoader" not in text, path
