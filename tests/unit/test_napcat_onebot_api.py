from trpg_service.adapters.napcat.onebot_api import (
    download_file_action,
    get_file_action,
    get_group_file_url_action,
    get_group_files_by_folder_action,
    get_group_root_files_action,
    get_image_action,
    upload_group_file_action,
)


def test_media_and_group_file_action_builders_do_not_assign_echo():
    assert get_image_action("abc.png") == {
        "action": "get_image",
        "params": {"file": "abc.png"},
    }
    assert get_file_action("file-id") == {
        "action": "get_file",
        "params": {"file_id": "file-id"},
    }
    assert download_file_action("https://example.test/a.txt") == {
        "action": "download_file",
        "params": {"url": "https://example.test/a.txt"},
    }
    assert get_group_root_files_action("100") == {
        "action": "get_group_root_files",
        "params": {"group_id": 100},
    }
    assert get_group_files_by_folder_action("100", "folder-a") == {
        "action": "get_group_files_by_folder",
        "params": {"group_id": 100, "folder_id": "folder-a"},
    }
    assert get_group_file_url_action("100", "file-a", 102) == {
        "action": "get_group_file_url",
        "params": {"group_id": 100, "file_id": "file-a", "busid": 102},
    }
    assert upload_group_file_action("100", "F:/tmp/a.zip", "a.zip", "/") == {
        "action": "upload_group_file",
        "params": {
            "group_id": 100,
            "file": "F:/tmp/a.zip",
            "name": "a.zip",
            "folder": "/",
        },
    }
