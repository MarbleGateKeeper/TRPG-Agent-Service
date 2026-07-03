from trpg_service.config import Settings


def test_settings_do_not_read_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=leaked-key\nMODEL_PROVIDER=openai-compatible\n"
    )
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    assert settings.openai_api_key == ""
    assert settings.model_provider == "fake"


def test_model_provider_forced_to_fake():
    import os

    assert os.environ["MODEL_PROVIDER"] == "fake"
