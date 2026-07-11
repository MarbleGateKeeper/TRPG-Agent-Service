import json

from trpg_service.diagnostic_redaction import redact_diagnostic_payload


def test_redact_diagnostics_removes_private_text_tokens_and_local_paths():
    payload = {
        "privateText": "secret",
        "apiKey": "sk-test",
        "path": r"D:\\Workspace\\TRPG Service Workspace\\artifact.zip",
        "nested": {"prompt": "full prompt"},
        "reason": "missing_safety",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert "secret" not in text
    assert "sk-test" not in text
    assert "Agent Works" not in text
    assert "full prompt" not in text
    assert redacted["reason"] == "missing_safety"


def test_redact_diagnostics_matches_unsafe_keys_case_underscore_and_hyphen_insensitive():
    payload = {
        "access_token": "token-value",
        "local-path": "/home/operator/.cache/trpg/artifact.zip",
        "Authorization": "Bearer sensitive",
        "Api_Key": "alternate-key",
        "safe_reason": "missing_lobby",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["access_token"] == "[redacted]"
    assert redacted["local-path"] == "[redacted]"
    assert redacted["Authorization"] == "[redacted]"
    assert redacted["Api_Key"] == "[redacted]"
    assert redacted["safe_reason"] == "missing_lobby"
    assert "token-value" not in text
    assert "/home/operator" not in text
    assert "Bearer sensitive" not in text
    assert "alternate-key" not in text


def test_redact_diagnostics_recurses_lists_and_tuples_while_preserving_safe_operational_fields():
    payload = {
        "reason": "missing_safety",
        "status": "blocked",
        "count": 3,
        "artifact_id": "artifact-123",
        "package_id": "package-456",
        "member_ids": ("member-a", "member-b"),
        "stage_session_id": "stage-session-789",
        "hash": "abc123def456",
        "items": [
            {"reason": "seat_conflict", "privateObjective": "hidden objective"},
            ("ok", {"promptText": "private prompt sentinel"}),
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["reason"] == "missing_safety"
    assert redacted["status"] == "blocked"
    assert redacted["count"] == 3
    assert redacted["artifact_id"] == "artifact-123"
    assert redacted["package_id"] == "package-456"
    assert redacted["member_ids"] == ["member-a", "member-b"]
    assert redacted["stage_session_id"] == "stage-session-789"
    assert redacted["hash"] == "abc123def456"
    assert redacted["items"][0]["reason"] == "seat_conflict"
    assert redacted["items"][0]["privateObjective"] == "[redacted]"
    assert redacted["items"][1] == ["ok", {"promptText": "[redacted]"}]
    assert "hidden objective" not in text
    assert "private prompt sentinel" not in text


def test_redact_diagnostics_preserves_prompt_budget_and_token_estimate_counters():
    payload = {
        "prompt_budget_estimate": 12000,
        "promptBudget": 9000,
        "prompt_token_estimate": 3000,
    }

    redacted = redact_diagnostic_payload(payload)

    assert redacted == payload


def test_redact_diagnostics_preserves_safe_token_budget_and_estimate_counters():
    payload = {
        "max_prompt_tokens": 12000,
        "maxPromptTokens": 12000,
        "max_context_tokens": 24000,
        "max_member_tokens": 4000,
        "token_estimate": 3000,
        "tokenEstimate": 3000,
        "prompt_token_estimate": 3000,
        "promptBudget": 9000,
        "prompt_budget_estimate": 12000,
    }

    redacted = redact_diagnostic_payload(payload)

    assert redacted == payload


def test_redact_diagnostics_preserves_private_route_count_not_private_content():
    payload = {
        "deliveryCounts": {"public": 2, "private": 1, "audit": 1},
        "private": "PRIVATE_SENTINEL",
        "privateCount": 3,
        "privateText": "PRIVATE_TEXT_SENTINEL",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["deliveryCounts"] == {"public": 2, "private": 1, "audit": 1}
    assert redacted["private"] == "[redacted]"
    assert redacted["privateCount"] == 3
    assert redacted["privateText"] == "[redacted]"
    assert "PRIVATE_SENTINEL" not in text
    assert "PRIVATE_TEXT_SENTINEL" not in text


def test_redact_diagnostics_still_redacts_raw_prompt_content_fields():
    payload = {
        "prompt": "PROMPT_SENTINEL_A",
        "full_prompt": "PROMPT_SENTINEL_B",
        "prompt_text": "PROMPT_SENTINEL_C",
        "promptText": "PROMPT_SENTINEL_D",
        "rawPrompt": "PROMPT_SENTINEL_E",
        "nested": {"system-prompt": "PROMPT_SENTINEL_F"},
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["prompt"] == "[redacted]"
    assert redacted["full_prompt"] == "[redacted]"
    assert redacted["prompt_text"] == "[redacted]"
    assert redacted["promptText"] == "[redacted]"
    assert redacted["rawPrompt"] == "[redacted]"
    assert redacted["nested"]["system-prompt"] == "[redacted]"
    assert "PROMPT_SENTINEL" not in text


def test_redact_diagnostics_redacts_credential_token_secrets_and_raw_prompt_fields():
    payload = {
        "token": "TOKEN_SENTINEL_A",
        "access_token": "TOKEN_SENTINEL_B",
        "accessToken": "TOKEN_SENTINEL_C",
        "api_token": "TOKEN_SENTINEL_D",
        "refresh-token": "TOKEN_SENTINEL_E",
        "prompt": "PROMPT_SENTINEL_A",
        "promptText": "PROMPT_SENTINEL_B",
        "full_prompt": "PROMPT_SENTINEL_C",
        "rawPrompt": "PROMPT_SENTINEL_D",
        "system-prompt": "PROMPT_SENTINEL_E",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert all(value == "[redacted]" for value in redacted.values())
    assert "TOKEN_SENTINEL" not in text
    assert "PROMPT_SENTINEL" not in text


def test_redact_diagnostics_redacts_local_path_substrings_inside_safe_strings():
    payload = {
        "message": (
            r"wrote artifact D:\\Workspace\\TRPG Service Workspace\\artifact.zip "
            "and cache /tmp/trpg/cache/result.json"
        ),
        "reason": "artifact_written",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["reason"] == "artifact_written"
    assert "[redacted-path]" in redacted["message"]
    assert "Agent Works" not in text
    assert "/tmp/trpg/cache" not in text


def test_redact_diagnostics_redacts_secret_shaped_substrings_inside_safe_strings():
    payload = {
        "reason": "sk-never-leak-api-key",
        "message": "authorization failed for Bearer never-leak-token-12345",
        "safe_reason": "missing_lobby",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["reason"] == "[redacted-secret]"
    assert redacted["message"] == "authorization failed for [redacted-secret]"
    assert redacted["safe_reason"] == "missing_lobby"
    assert "sk-never-leak-api-key" not in text
    assert "never-leak-token-12345" not in text


def test_redact_diagnostics_redacts_broad_local_path_substrings_inside_safe_strings():
    payload = {
        "messages": [
            r"cache dir D:\\Workspace\\TRPG Service Workspace",
            r"cache file D:\\Workspace\\TRPG Service Workspace\\artifact file.zip",
            "home file /home/operator/My Project/artifact.zip",
            "workspace file /workspace/project/artifact.zip",
            "workspaces file /workspaces/project/artifact.zip",
            "mnt file /mnt/c/Users/operator/cache.zip",
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["messages"] == [
        "cache dir [redacted-path]",
        "cache file [redacted-path]",
        "home file [redacted-path]",
        "workspace file [redacted-path]",
        "workspaces file [redacted-path]",
        "mnt file [redacted-path]",
    ]
    assert "Agent Works" not in text
    assert "TRPG Service Workspace" not in text
    assert "artifact file.zip" not in text
    assert "/home/operator/My Project/artifact.zip" not in text
    assert "/workspace/project/artifact.zip" not in text
    assert "/workspaces/project/artifact.zip" not in text
    assert "/mnt/c/Users/operator/cache.zip" not in text


def test_redact_diagnostics_redacts_bare_posix_local_roots_inside_safe_strings():
    payload = {
        "messages": [
            "cache /workspace",
            "cache /workspaces",
            "cache /mnt",
            "cache /tmp",
            "cache /var/tmp",
            "cache /private/tmp",
            "cache /home",
            "cache /Users",
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["messages"] == [
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
        "cache [redacted-path]",
    ]
    assert "/workspace" not in text
    assert "/workspaces" not in text
    assert "/mnt" not in text
    assert "/tmp" not in text
    assert "/var/tmp" not in text
    assert "/private/tmp" not in text
    assert "/home" not in text
    assert "/Users" not in text


def test_redact_diagnostics_preserves_status_text_after_comma_path_boundary():
    payload = {
        "messages": [
            r"artifact D:\\Workspace\\TRPG Service Workspace\\artifact.zip, status blocked",
            "artifact /workspace/project/artifact.zip, status blocked",
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["messages"] == [
        "artifact [redacted-path], status blocked",
        "artifact [redacted-path], status blocked",
    ]
    assert "Agent Works" not in text
    assert "TRPG Service Workspace" not in text
    assert "/workspace/project/artifact.zip" not in text
    assert ", status blocked" in redacted["messages"][0]
    assert ", status blocked" in redacted["messages"][1]


def test_redact_diagnostics_redacts_mnt_workspace_and_workspaces_path_substrings():
    payload = {
        "messages": [
            "cached at /mnt/data/cache/artifact.zip",
            "source at /workspace/project/cache/file.json",
            "source at /workspaces/project/cache/file.json",
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["messages"] == [
        "cached at [redacted-path]",
        "source at [redacted-path]",
        "source at [redacted-path]",
    ]
    assert "/mnt/data/cache/artifact.zip" not in text
    assert "/workspace/project/cache/file.json" not in text
    assert "/workspaces/project/cache/file.json" not in text


def test_redact_diagnostics_redacts_full_windows_path_with_spaces_in_filename():
    payload = {
        "message": r"cache at D:\\Workspace\\TRPG Service Workspace\\artifact file.zip",
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert redacted["message"] == "cache at [redacted-path]"
    assert "Agent Works" not in text
    assert "TRPG Service Workspace" not in text
    assert "artifact file.zip" not in text
    assert "file.zip" not in text


def test_redact_diagnostics_serialized_json_contains_no_private_or_prompt_sentinels():
    payload = {
        "safe": [
            {"privateSafetyText": "PRIVATE_SENTINEL"},
            {"full_prompt": "PROMPT_SENTINEL"},
            {"summary": "public status"},
        ],
    }

    redacted = redact_diagnostic_payload(payload)
    text = json.dumps(redacted, ensure_ascii=False)

    assert "PRIVATE_SENTINEL" not in text
    assert "PROMPT_SENTINEL" not in text
    assert redacted["safe"][2]["summary"] == "public status"


def test_redact_error_detail_strips_credentials_and_keeps_message():
    from trpg_service.diagnostic_redaction import redact_error_detail

    detail = redact_error_detail(
        "provider unavailable api_key=secret-token Bearer abc123456789 "
        "sk-live0123456789: 模型 gpt-x 不支持 chat completions 协议"
    )

    assert "secret-token" not in detail
    assert "abc123456789" not in detail
    assert "sk-live0123456789" not in detail
    assert "provider unavailable" in detail
    assert "不支持 chat completions" in detail
    assert "C:/secret" not in redact_error_detail("failed at C:/secret/config.json")


def test_redact_error_detail_handles_colon_assignments_and_plain_text():
    from trpg_service.diagnostic_redaction import redact_error_detail

    assert "hunter2" not in redact_error_detail("password: hunter2")
    assert redact_error_detail("普通错误信息") == "普通错误信息"
    assert redact_error_detail("") == ""
