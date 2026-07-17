import io
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

from trpg_service.engine_bridge import rule_package as rule_package_bridge
from trpg_service.engine_bridge.rule_package import RulePackageVerificationBridge

CAPTURE_LIMIT = 32768
TRUNCATION_MARKER = "... [truncated]"


def _bundle(tmp_path: Path) -> Path:
    bundle_dir = tmp_path / "risk-die.ruleengine"
    bundle_dir.mkdir()
    return bundle_dir


def _success_report() -> dict:
    return {
        "ok": True,
        "errors": [],
        "examples": [{"desc": "risk die adds one", "passed": True}],
        "contentExamples": [{"desc": "item content is usable", "passed": True}],
        "summary": "Rule examples 1/1",
    }


def _deny_subprocess(*_args, **_kwargs):
    raise AssertionError("rule package bridge must not launch a subprocess")


def test_rule_package_verification_bridge_uses_vendored_verifier_in_process(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)
    calls = []

    def fake_verify(path: Path) -> dict:
        calls.append(path)
        return _success_report()

    monkeypatch.setattr(rule_package_bridge, "verify_bundle", fake_verify)
    monkeypatch.setattr(subprocess, "run", _deny_subprocess)

    report = RulePackageVerificationBridge().verify(bundle_dir)

    assert report["ok"] is True
    assert report["errors"] == []
    assert report["examples"] == [
        {"desc": "risk die adds one", "passed": True}
    ]
    assert report["contentExamples"] == [
        {"desc": "item content is usable", "passed": True}
    ]
    assert report["summary"] == "Rule examples 1/1"
    assert calls == [bundle_dir]
    assert Path(report["command"][-2]).name == "verify_bundle.py"
    assert Path(report["command"][-1]) == bundle_dir
    assert report["returncode"] == 0
    assert report["stdout"] == ""
    assert report["stderr"] == ""


def test_rule_package_verification_bridge_times_out_fail_closed(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)

    def slow_verify(_path: Path) -> dict:
        time.sleep(0.2)
        return _success_report()

    monkeypatch.setattr(rule_package_bridge, "verify_bundle", slow_verify)

    report = RulePackageVerificationBridge(timeout_sec=0.01).verify(bundle_dir)

    assert report["ok"] is False
    assert report["summary"] == "source verifier timed out"
    assert report["errors"] == ["source verifier timed out after 0.01 seconds"]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["returncode"] == -1


def test_timed_out_verifier_does_not_capture_other_threads_output(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)
    started = Event()
    release = Event()
    finished = Event()
    outside_stream = io.StringIO()

    def blocked_verify(_path: Path) -> dict:
        started.set()
        try:
            release.wait(timeout=1.0)
            return _success_report()
        finally:
            finished.set()

    monkeypatch.setattr(rule_package_bridge, "verify_bundle", blocked_verify)
    monkeypatch.setattr(sys, "stdout", outside_stream)

    RulePackageVerificationBridge(timeout_sec=0.3).verify(bundle_dir)
    assert started.is_set()
    try:
        print("outside-verifier-output")
    finally:
        release.set()
        assert finished.wait(timeout=1.0)
        time.sleep(0.01)

    assert "outside-verifier-output" in outside_stream.getvalue()


def test_rule_package_verification_bridge_bounds_captured_output(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)

    def noisy_verify(_path: Path) -> dict:
        print("O" * 50000)
        import sys

        sys.stderr.write("E" * 50000)
        return _success_report()

    monkeypatch.setattr(rule_package_bridge, "verify_bundle", noisy_verify)

    report = RulePackageVerificationBridge().verify(bundle_dir)

    assert report["ok"] is True
    assert len(report["stdout"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert len(report["stderr"]) <= CAPTURE_LIMIT + len(TRUNCATION_MARKER)
    assert TRUNCATION_MARKER in report["stdout"]
    assert TRUNCATION_MARKER in report["stderr"]


def test_rule_package_verification_bridge_normalizes_malformed_report_fail_closed(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)
    monkeypatch.setattr(
        rule_package_bridge,
        "verify_bundle",
        lambda _path: {
            "ok": "false",
            "errors": "bad errors",
            "examples": "bad examples",
            "contentExamples": "bad content examples",
            "summary": {"bad": "summary"},
        },
    )

    report = RulePackageVerificationBridge().verify(bundle_dir)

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


def test_rule_package_verification_bridge_handles_verifier_exception(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)

    def exploding_verify(_path: Path) -> dict:
        raise RuntimeError("verifier exploded")

    monkeypatch.setattr(rule_package_bridge, "verify_bundle", exploding_verify)

    report = RulePackageVerificationBridge().verify(bundle_dir)

    assert report["ok"] is False
    assert report["errors"] == [
        "source verifier failed: RuntimeError('verifier exploded')"
    ]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["summary"] == "source verifier exception"
    assert report["returncode"] == 1


def test_rule_package_verification_bridge_handles_non_dict_report(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)
    monkeypatch.setattr(
        rule_package_bridge,
        "verify_bundle",
        lambda _path: ["not", "a", "dict"],
    )

    report = RulePackageVerificationBridge().verify(bundle_dir)

    assert report["ok"] is False
    assert report["errors"] == ["source verifier returned a non-object report"]
    assert report["examples"] == []
    assert report["contentExamples"] == []
    assert report["summary"] == "source verifier invalid report"
    assert report["returncode"] == 1


def test_rule_package_verification_bridge_compacts_errors_and_summary(
    tmp_path,
    monkeypatch,
):
    bundle_dir = _bundle(tmp_path)
    monkeypatch.setattr(
        rule_package_bridge,
        "verify_bundle",
        lambda _path: {
            "ok": False,
            "errors": ["x" * 400 for _index in range(12)],
            "examples": [],
            "contentExamples": [],
            "summary": "s" * 600,
        },
    )

    report = RulePackageVerificationBridge().verify(bundle_dir)

    assert len(report["errors"]) == 10
    assert all(len(error) == 300 for error in report["errors"])
    assert len(report["summary"]) == 500
