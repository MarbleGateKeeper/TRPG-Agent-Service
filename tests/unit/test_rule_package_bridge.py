from pathlib import Path

from trpg_service.engine_bridge.rule_package import RulePackageVerificationBridge


CAPTURE_LIMIT = 32768
TRUNCATION_MARKER = "... [truncated]"


def write_fake_source_verifier(source_root: Path) -> None:
    engine_dir = source_root / "engine"
    engine_dir.mkdir(parents=True)
    (engine_dir / "verify_bundle.py").write_text(
        "from pathlib import Path\n"
        "import sys\n\n"
        "def verify_bundle(bundle_dir):\n"
        "    bundle_dir = Path(bundle_dir)\n"
        "    mode = (bundle_dir / 'mode.txt').read_text(encoding='utf-8').strip()\n"
        "    expected_cwd = (bundle_dir / 'expected-cwd.txt').read_text(encoding='utf-8')\n"
        "    if str(Path.cwd()) != expected_cwd:\n"
        "        return {\n"
        "            'ok': False,\n"
        "            'errors': [f'wrong cwd: {Path.cwd()}'],\n"
        "            'examples': [],\n"
        "            'contentExamples': [],\n"
        "            'summary': 'wrong cwd',\n"
        "        }\n"
        "    if mode == 'raise':\n"
        "        raise RuntimeError('verifier exploded')\n"
        "    if mode == 'sleep':\n"
        "        import time\n"
        "        time.sleep(5)\n"
        "    if mode == 'noisy':\n"
        "        print('O' * 50000)\n"
        "        sys.stderr.write('E' * 50000)\n"
        "    if mode == 'non-dict':\n"
        "        return ['not', 'a', 'dict']\n"
        "    if mode == 'malformed':\n"
        "        return {\n"
        "            'ok': 'false',\n"
        "            'errors': 'bad errors',\n"
        "            'examples': 'bad examples',\n"
        "            'contentExamples': 'bad content examples',\n"
        "            'summary': {'bad': 'summary'},\n"
        "        }\n"
        "    return {\n"
        "        'ok': True,\n"
        "        'errors': [],\n"
        "        'examples': [{'desc': 'risk die adds one', 'passed': True}],\n"
        "        'contentExamples': [{'desc': 'item content is usable', 'passed': True}],\n"
        "        'summary': 'Rule examples 1/1',\n"
        "    }\n",
        encoding="utf-8",
    )


def write_ruleengine_package(
    bundle_dir: Path,
    source_root: Path,
    *,
    mode: str = "success",
) -> None:
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "mode.txt").write_text(mode, encoding="utf-8")
    (bundle_dir / "expected-cwd.txt").write_text(str(source_root), encoding="utf-8")


def test_rule_package_verification_bridge_uses_source_verifier_subprocess(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source)

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is True
    assert report["errors"] == []
    assert report["examples"] == [
        {"desc": "risk die adds one", "passed": True}
    ]
    assert report["contentExamples"] == [
        {"desc": "item content is usable", "passed": True}
    ]
    assert report["summary"] == "Rule examples 1/1"
    assert Path(report["command"][-2]).name == "verify_bundle.py"
    assert Path(report["command"][-1]) == bundle_dir
    assert report["returncode"] == 0
    assert isinstance(report["stdout"], str)
    assert isinstance(report["stderr"], str)


def test_rule_package_verification_bridge_does_not_write_source_pycache(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source)

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is True
    assert list(source.rglob("__pycache__")) == []


def test_rule_package_verification_bridge_times_out_fail_closed(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source, mode="sleep")

    report = RulePackageVerificationBridge(source, timeout_sec=0.1).verify(bundle_dir)

    assert report["ok"] is False
    assert report["summary"] == "source verifier timed out"
    assert report["errors"] == ["source verifier timed out after 0.1 seconds"]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["returncode"] == -1


def test_rule_package_verification_bridge_bounds_captured_output(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source, mode="noisy")

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is True
    assert report["errors"] == []
    assert report["examples"] == [
        {"desc": "risk die adds one", "passed": True}
    ]
    assert report["contentExamples"] == [
        {"desc": "item content is usable", "passed": True}
    ]
    assert report["summary"] == "Rule examples 1/1"
    assert len(report["stdout"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert len(report["stderr"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert TRUNCATION_MARKER in report["stdout"]
    assert TRUNCATION_MARKER in report["stderr"]


def test_rule_package_verification_bridge_normalizes_malformed_report_fail_closed(
    tmp_path,
):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source, mode="malformed")

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is False
    assert report["errors"] == [
        "invalid_rule_package_verification_report.ok",
        "invalid_rule_package_verification_report.errors",
        "invalid_rule_package_verification_report.examples",
        "invalid_rule_package_verification_report.contentExamples",
        "invalid_rule_package_verification_report.summary",
    ]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["summary"] == ""
    assert report["returncode"] == 0


def test_rule_package_verification_bridge_handles_verifier_exception(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source, mode="raise")

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is False
    assert report["errors"] == [
        "source verifier failed: RuntimeError('verifier exploded')"
    ]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["summary"] == "source verifier exception"
    assert report["returncode"] == 1


def test_rule_package_verification_bridge_handles_non_dict_report(tmp_path):
    source = tmp_path / "source"
    bundle_dir = tmp_path / "risk-die.ruleengine"
    write_fake_source_verifier(source)
    write_ruleengine_package(bundle_dir, source, mode="non-dict")

    report = RulePackageVerificationBridge(source).verify(bundle_dir)

    assert report["ok"] is False
    assert report["errors"] == ["source verifier returned a non-object report"]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["summary"] == "source verifier invalid report"
    assert report["returncode"] == 1
