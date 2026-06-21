from uuid import uuid4


def onebot_action(action: str, params: dict) -> dict:
    return {"action": action, "params": params, "echo": f"echo_{uuid4().hex}"}
