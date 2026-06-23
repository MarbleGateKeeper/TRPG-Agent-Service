import json
from pathlib import Path

from trpg_service.engine_bridge.rule_package import RulePackageVerificationBridge


SOURCE_SKILL = Path(r"D:\Workspace\TRPG Discussion")


def write_ruleengine_package(bundle_dir: Path) -> None:
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "content").mkdir()
    (bundle_dir / "risk-die.ruleengine.json").write_text(
        json.dumps(
            {
                "meta": {"id": "risk-die", "version": "0.1.0"},
                "entry": "engine.py",
                "rulesDoc": "rules.md",
                "vocab": "vocab.json",
                "contentSchema": "content-schema.json",
                "content": ["content/items.json"],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    (bundle_dir / "engine.py").write_text(
        "def resolve(request, state):\n"
        "    risk = int(request.get('risk', 1))\n"
        "    return {'ok': True, 'risk': risk, 'total': risk + 1}\n\n"
        "def run_examples():\n"
        "    result = resolve({'risk': 2}, {})\n"
        "    return [{'desc': 'risk die adds one', 'passed': result['total'] == 3}]\n\n"
        "def validate_content(content_type, item):\n"
        "    return []\n\n"
        "def can_create(item, state=None):\n"
        "    return True\n\n"
        "def content_examples():\n"
        "    return [{'desc': 'item content is usable', 'passed': True}]\n",
        encoding="utf-8",
    )
    (bundle_dir / "rules.md").write_text(
        "# Risk Die\n\nRoll a risk die and add one.",
        encoding="utf-8",
    )
    (bundle_dir / "vocab.json").write_text(
        json.dumps({"abilities": ["push"]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (bundle_dir / "content-schema.json").write_text(
        json.dumps(
            {
                "types": {
                    "item": {
                        "shape": {
                            "required": ["id", "type", "name", "ability"],
                            "fields": {
                                "id": {"type": "string"},
                                "type": {"type": "string"},
                                "name": {"type": "string"},
                                "ability": {"type": "string"},
                            },
                        },
                        "vocabRefs": [{"path": "ability", "vocab": "abilities"}],
                        "runtimeExtensible": {
                            "stage": "prepare",
                            "createGate": "can_create",
                        },
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    (bundle_dir / "content" / "items.json").write_text(
        json.dumps(
            [{"id": "rope", "type": "item", "name": "Rope", "ability": "push"}],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def test_rule_package_verification_bridge_uses_source_verifier(tmp_path):
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_ruleengine_package(bundle_dir)

    report = RulePackageVerificationBridge(SOURCE_SKILL).verify(bundle_dir)

    assert report["ok"] is True
    assert report["errors"] == []
    assert report["examples"] == [
        {"desc": "risk die adds one", "passed": True}
    ]
    assert report["contentExamples"] == [
        {"desc": "item content is usable", "passed": True}
    ]
    assert "summary" in report
    assert Path(report["command"][-2]).name == "verify_bundle.py"
    assert Path(report["command"][-1]) == bundle_dir
    assert report["returncode"] == 0
    assert isinstance(report["stdout"], str)
    assert isinstance(report["stderr"], str)
