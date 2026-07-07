from uuid import uuid4


def onebot_action(action: str, params: dict) -> dict:
    return {"action": action, "params": params, "echo": f"echo_{uuid4().hex}"}


def napcat_api_action(action: str, params: dict) -> dict:
    return {"action": action, "params": params}


def get_image_action(file: str) -> dict:
    return napcat_api_action("get_image", {"file": file})


def get_file_action(file_id: str) -> dict:
    return napcat_api_action("get_file", {"file_id": file_id})


def download_file_action(url: str) -> dict:
    return napcat_api_action("download_file", {"url": url})


def get_group_root_files_action(group_id: str | int) -> dict:
    return napcat_api_action("get_group_root_files", {"group_id": int(group_id)})


def get_group_files_by_folder_action(group_id: str | int, folder_id: str) -> dict:
    return napcat_api_action(
        "get_group_files_by_folder",
        {"group_id": int(group_id), "folder_id": folder_id},
    )


def get_group_file_url_action(group_id: str | int, file_id: str, busid: int | str) -> dict:
    return napcat_api_action(
        "get_group_file_url",
        {"group_id": int(group_id), "file_id": file_id, "busid": int(busid)},
    )


def upload_group_file_action(
    group_id: str | int,
    file_path: str,
    name: str,
    folder: str = "/",
) -> dict:
    return napcat_api_action(
        "upload_group_file",
        {
            "group_id": int(group_id),
            "file": file_path,
            "name": name,
            "folder": folder,
        },
    )


def upload_private_file_action(
    user_id: str | int,
    file_path: str,
    name: str,
) -> dict:
    return napcat_api_action(
        "upload_private_file",
        {
            "user_id": int(user_id),
            "file": file_path,
            "name": name,
        },
    )
