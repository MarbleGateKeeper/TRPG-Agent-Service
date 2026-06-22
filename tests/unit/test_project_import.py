from fastapi import FastAPI


def test_package_imports_and_app_factory_exists():
    import trpg_service
    from trpg_service.main import create_app

    assert trpg_service.__version__ == "0.1.0"
    app = create_app()
    assert isinstance(app, FastAPI)
    assert app.title == "Obsidian Gate"
