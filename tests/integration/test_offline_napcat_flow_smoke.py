from trpg_service.smoke.napcat_flow import run_offline_napcat_flow


def test_offline_napcat_flow_smoke_runs_platform_lifecycle(tmp_path):
    report = run_offline_napcat_flow(tmp_path)

    assert report["ok"] is True
    assert report["accounts"] == {
        "hostQqUserId": "200",
        "playerQqUserId": "201",
        "autoProvisioned": True,
        "webLogin": True,
    }
    assert report["table"]["tableId"].startswith("tbl_")
    assert report["table"]["runId"].startswith("run_")
    assert report["table"]["seatCount"] == 2
    assert report["table"]["cardSnapshotCount"] == 2
    assert report["run"]["currentRunArtifactId"].startswith("art_")
    assert report["run"]["groupActions"] >= 1
    assert report["run"]["privateUserIds"] == [200, 201]
    assert report["settlement"]["status"] == "completed"
    assert report["settlement"]["publicLogRef"]
    assert len(report["settlement"]["privateLogRefs"]) == 2
    assert report["settlement"]["revealRef"]
    assert report["settlement"]["decisionNarrative"]
    assert report["records"]["tableRecordReadable"] is True
    assert report["records"]["personalRecordReadable"] is True
    assert report["records"]["authorRecordReadable"] is True
    assert report["records"]["terminalNodeKind"] == "settled"
    assert report["records"]["resourceIdsOpaque"] is True
    assert report["records"]["outsiderGets404"] is True
    assert report["records"]["safetyCanaryWithheld"] is True
    assert report["checks"] == {
        "hostAutoProvisioned": True,
        "playerAutoProvisioned": True,
        "webLogin": True,
        "tableOpened": True,
        "invitationDelivered": True,
        "cardsReady": True,
        "snapshotsCreated": True,
        "runStarted": True,
        "publicAndPrivateDelivery": True,
        "runStatePersisted": True,
        "settlementCompleted": True,
        "settlementRefsReadable": True,
        "decisionNarrativeRecorded": True,
        "recordsHallReadable": True,
        "safetySourceWithheld": True,
    }
