from trpg_service.smoke.napcat_flow import run_offline_napcat_flow


def test_offline_napcat_flow_smoke_runs_representative_build_prepare_run(tmp_path):
    report = run_offline_napcat_flow(tmp_path)

    assert report["ok"] is True
    assert report["build"]["scenarioBundleId"].startswith("art_")
    assert report["build"]["source"] == "fixture"
    assert report["build"]["bundleStatus"] == "valid"
    assert report["prepare"]["preparedBundleId"].startswith("art_")
    assert report["prepare"]["source"] == "fixture"
    assert report["prepare"]["sourceScenarioBundleId"] == report["build"][
        "scenarioBundleId"
    ]
    assert report["prepare"]["bundleStatus"] == "valid"
    assert report["run"]["settleText"] == "settle turn"
    assert report["run"]["groupActions"] >= 1
    assert report["run"]["privateActions"] >= 4
    assert report["run"]["privateRoutes"] == [
        {"userId": 200, "message": "Only Lin feels the key warm."},
        {"userId": 201, "message": "Only Mara hears the second bell."},
        {"userId": 200, "message": "Both keys turn in the hidden lock."},
        {"userId": 201, "message": "Both keys turn in the hidden lock."},
    ]
    assert report["run"]["currentRunArtifactId"].startswith("art_")
    assert report["run"]["promptDiagnostics"]["budgeted"] is True
    assert report["checks"] == {
        "buildScenarioBundleCreated": True,
        "preparedBundleCreated": True,
        "runStarted": True,
        "naturalLanguageSettle": True,
        "publicAndPrivateDelivery": True,
        "multiUserPrivateRouting": True,
        "runStatePersisted": True,
        "runPromptBudgeted": True,
        "buildWorkbenchEntryDoesNotRouteGroupFollowups": True,
        "prepareStageSessionRoutesFollowups": True,
    }
    assert report["stageSessions"] == {
        "usesStageSessions": True,
        "buildTexts": [],
        "buildWorkbenchGroupAck": (
            "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
        ),
        "buildWorkbenchPrivateLinkSent": True,
        "groupRouteAfterBuildEntry": None,
        "prepareTexts": [
            "Use the observatory scenario.",
            "confirm my private safety line is eye injury.",
        ],
        "coauthorPrivateRouteAfterPrepare": None,
        "groupRouteAfterPrepare": "prepare-world",
        "privateRouteAfterPrepare": ["500", "prepare-world"],
        "privatePrepareReply": {
            "action": "send_private_msg",
            "params": {"user_id": 200, "message": "private prepare noted"},
        },
    }
