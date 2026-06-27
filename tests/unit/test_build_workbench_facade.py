from trpg_service.build_workbench.facade import (
    WorkbenchContext,
    require_active_writable,
    service_error,
)


def test_require_active_writable_accepts_active_stage_and_session():
    context = WorkbenchContext(
        stage_session_id="stg_1",
        owner_user_id="200",
        group_id="100",
        stage_session_status="active",
        workspace={
            "buildWorkbench": {
                "session": {
                    "status": "active",
                    "activeIdleExpiresAt": "2099-01-01T00:00:00+00:00",
                }
            }
        },
        token="bw_token",
    )

    require_active_writable(context)


def test_require_active_writable_rejects_terminal_session():
    context = WorkbenchContext(
        stage_session_id="stg_1",
        owner_user_id="200",
        group_id="100",
        stage_session_status="active",
        workspace={
            "buildWorkbench": {
                "session": {
                    "status": "sealed",
                    "artifactRetentionExpiresAt": "2099-01-01T00:00:00+00:00",
                }
            }
        },
        token="bw_token",
    )

    try:
        require_active_writable(context)
    except ValueError as exc:
        assert str(exc) == "workbench_not_active"
    else:
        raise AssertionError("expected workbench_not_active")


def test_service_error_preserves_payload_when_reason_is_missing():
    result = {"ok": False, "details": {"field": "value"}}

    error = service_error(result)

    assert error.status_code == 400
    assert error.reason == ""
    assert error.payload == result
