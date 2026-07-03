import importlib


def test_importing_main_has_no_module_level_app():
    module = importlib.import_module("trpg_service.main")
    assert not hasattr(module, "app"), (
        "trpg_service.main must not build an app at import time; "
        "use `uvicorn trpg_service.main:create_app --factory`"
    )
