from invariex.config import DbConfig, Settings


def test_default_path_is_a_directory_of_job_files():
    cfg = DbConfig.from_env({})
    assert cfg.path.endswith("jobs")
    assert "job files" in cfg.describe


def test_db_path_env_overrides_default():
    assert DbConfig.from_env({"INVARIEX_DB_PATH": "/x/y"}).path == "/x/y"


def test_removed_turso_settings_are_ignored():
    cfg = DbConfig.from_env(
        {"TURSO_DATABASE_URL": "libsql://db.turso.io", "TURSO_AUTH_TOKEN": "tok"}
    )
    assert cfg == DbConfig.from_env({})


def test_settings_llm_availability():
    assert Settings.from_env({}).llm_available is False
    assert Settings.from_env({"ANTHROPIC_API_KEY": "sk-x"}).llm_available is True


def test_settings_model_override():
    assert Settings.from_env({"INVARIEX_MODEL": "claude-x"}).model == "claude-x"
