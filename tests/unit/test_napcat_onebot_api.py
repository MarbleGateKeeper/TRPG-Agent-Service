from trpg_service.adapters.napcat import onebot_api


def test_media_and_group_file_action_builders_do_not_assign_echo():
    assert onebot_api.get_image_action("abc.png") == {
        "action": "get_image",
        "params": {"file": "abc.png"},
    }
    assert onebot_api.get_file_action("file-id") == {
        "action": "get_file",
        "params": {"file_id": "file-id"},
    }
    assert onebot_api.download_file_action("https://example.test/a.txt") == {
        "action": "download_file",
        "params": {"url": "https://example.test/a.txt"},
    }
    assert onebot_api.get_group_root_files_action("100") == {
        "action": "get_group_root_files",
        "params": {"group_id": 100},
    }
    assert onebot_api.get_group_files_by_folder_action("100", "folder-a") == {
        "action": "get_group_files_by_folder",
        "params": {"group_id": 100, "folder_id": "folder-a"},
    }
    assert onebot_api.get_group_file_url_action("100", "file-a", 102) == {
        "action": "get_group_file_url",
        "params": {"group_id": 100, "file_id": "file-a", "busid": 102},
    }
