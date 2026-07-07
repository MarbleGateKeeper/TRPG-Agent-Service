import json

from trpg_service.build_workbench.material_registry import (
    selected_material_prompt_view,
    sync_workbench_materials_to_material_index,
)


def test_sync_workbench_materials_to_material_index_adds_uploaded_materials():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_1",
                    "fileName": "notes.txt",
                    "status": "verified",
                    "artifactId": "art_1",
                    "sha256": "a" * 64,
                    "sizeBytes": 12,
                }
            ]
        }
    }

    sync_workbench_materials_to_material_index(workspace)

    assert workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "build-workbench-upload",
            "title": "notes.txt",
            "summary": "作者上传的参考材料：notes.txt",
            "fileName": "notes.txt",
            "sha256": "a" * 64,
            "sizeBytes": 12,
            "artifactId": "art_1",
            "source": "build-workbench",
            "status": "verified",
        }
    ]


def test_sync_does_not_duplicate_existing_material_index_entry():
    workspace = {
        "materialIndex": [{"id": "mat_1", "title": "Old title"}],
        "buildWorkbench": {"materials": [{"id": "mat_1", "fileName": "notes.txt"}]},
    }

    sync_workbench_materials_to_material_index(workspace)

    assert len(workspace["materialIndex"]) == 1
    assert workspace["materialIndex"][0]["title"] == "Old title"


def test_sync_updates_existing_build_workbench_owned_material_index_entry():
    workspace = {
        "materialIndex": [
            {
                "id": "mat_1",
                "kind": "build-workbench-upload",
                "title": "old.txt",
                "summary": "old summary",
                "source": "build-workbench",
                "status": "stored",
            }
        ],
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_1",
                    "fileName": "notes.txt",
                    "status": "verified",
                    "artifactId": "art_1",
                }
            ]
        },
    }

    sync_workbench_materials_to_material_index(workspace)

    assert workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "build-workbench-upload",
            "title": "notes.txt",
            "summary": "作者上传的参考材料：notes.txt",
            "fileName": "notes.txt",
            "artifactId": "art_1",
            "source": "build-workbench",
            "status": "verified",
        }
    ]


def test_sync_preserves_non_build_workbench_material_index_entry_with_same_id():
    workspace = {
        "materialIndex": [
            {
                "id": "mat_1",
                "kind": "url",
                "title": "External note",
                "source": {"tool": "search_web"},
                "status": "read",
            }
        ],
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_1",
                    "fileName": "notes.txt",
                    "status": "verified",
                    "artifactId": "art_1",
                }
            ]
        },
    }

    sync_workbench_materials_to_material_index(workspace)

    assert workspace["materialIndex"] == [
        {
            "id": "mat_1",
            "kind": "url",
            "title": "External note",
            "source": {"tool": "search_web"},
            "status": "read",
        }
    ]


def test_selected_material_prompt_view_returns_author_visible_summaries():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {"id": "mat_1", "fileName": "notes.txt", "status": "verified"},
                {"id": "mat_2", "fileName": "map.png", "status": "stored"},
            ]
        }
    }

    view = selected_material_prompt_view(workspace, ["mat_2", "missing"])

    assert view == [
        {
            "id": "mat_2",
            "title": "map.png",
            "status": "stored",
            "artifactId": None,
        }
    ]


def test_selected_material_prompt_view_sanitizes_unsafe_metadata():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_safe",
                    "title": "Safe Notes",
                    "status": "verified",
                    "artifactId": "art_123",
                },
                {
                    "id": "mat_unsafe",
                    "title": "C:/secret/map.png",
                    "fileName": "https://secret.example/file?token=hidden-token",
                    "status": "verified<script>",
                    "artifactId": "art_hidden-token_" + ("x" * 120),
                },
            ]
        }
    }

    view = selected_material_prompt_view(workspace, ["mat_safe", "mat_unsafe"])

    assert view == [
        {
            "id": "mat_safe",
            "title": "Safe Notes",
            "status": "verified",
            "artifactId": "art_123",
        },
        {
            "id": "mat_unsafe",
            "title": "mat_unsafe",
            "status": None,
            "artifactId": None,
        },
    ]
    payload = json.dumps(view, ensure_ascii=False)
    assert "C:/secret/map.png" not in payload
    assert "https://secret.example/file" not in payload
    assert "hidden-token" not in payload
    assert "verified<script>" not in payload


def test_selected_material_prompt_view_rejects_secret_like_titles():
    jwt_like = (
        "eyJhbGciOiJIUzI1NiJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    workspace = {
        "buildWorkbench": {
            "materials": [
                {"id": "mat_auth", "title": "authorization=Bearer sk-hidden123"},
                {"id": "mat_pwd", "title": "password=hidden-value"},
                {"id": "mat_sk", "title": "sk-hidden123"},
                {"id": "mat_ghp", "title": "ghp_hidden123456"},
                {"id": "mat_jwt", "title": jwt_like},
                {"id": "mat_api", "title": "api key: abc123"},
                {"id": "mat_owner", "title": "owner token abc123"},
                {"id": "mat_safe", "title": "Safe Notes"},
            ]
        }
    }

    view = selected_material_prompt_view(
        workspace,
        [
            "mat_auth",
            "mat_pwd",
            "mat_sk",
            "mat_ghp",
            "mat_jwt",
            "mat_api",
            "mat_owner",
            "mat_safe",
        ],
    )

    assert [item["title"] for item in view] == [
        "mat_auth",
        "mat_pwd",
        "mat_sk",
        "mat_ghp",
        "mat_jwt",
        "mat_api",
        "mat_owner",
        "Safe Notes",
    ]
    payload = json.dumps(view, ensure_ascii=False)
    assert "authorization=Bearer sk-hidden123" not in payload
    assert "password=hidden-value" not in payload
    assert "sk-hidden123" not in payload
    assert "ghp_hidden123456" not in payload
    assert jwt_like not in payload
    assert "api key: abc123" not in payload
    assert "owner token abc123" not in payload


def test_selected_material_prompt_view_bounds_title_length_and_strips_controls():
    workspace = {
        "buildWorkbench": {
            "materials": [
                {
                    "id": "mat_long",
                    "title": ("A" * 120) + "\nsecret-tail",
                    "status": "stored",
                    "artifactId": "art_456",
                }
            ]
        }
    }

    view = selected_material_prompt_view(workspace, ["mat_long"])

    assert len(view[0]["title"]) <= 80
    assert "\n" not in view[0]["title"]
    assert "secret-tail" not in view[0]["title"]
