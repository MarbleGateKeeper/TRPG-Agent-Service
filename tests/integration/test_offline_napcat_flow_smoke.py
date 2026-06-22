from trpg_service.smoke.napcat_flow import run_offline_napcat_flow


def test_offline_napcat_flow_smoke_runs_representative_build_prepare_run(tmp_path):
    report = run_offline_napcat_flow(tmp_path)

    assert report["ok"] is True
    assert report["build"]["scenarioBundleId"].startswith("art_")
    assert report["build"]["jobStatus"] == "completed"
    assert report["prepare"]["preparedBundleId"].startswith("art_")
    assert report["prepare"]["jobStatus"] == "completed"
    assert report["run"]["groupActions"] >= 1
    assert report["run"]["privateActions"] >= 1
    assert report["run"]["currentRunArtifactId"].startswith("art_")
    assert report["checks"] == {
        "buildScenarioBundleCreated": True,
        "preparedBundleCreated": True,
        "runStarted": True,
        "publicAndPrivateDelivery": True,
        "runStatePersisted": True,
    }
