from invariex.config import DbConfig, Settings


def test_local_mode_by_default():
    cfg = DbConfig.from_env({})
    assert cfg.mode == "local"
    assert "local libSQL" in cfg.describe


def test_remote_mode_when_url_set():
    cfg = DbConfig.from_env(
        {"TURSO_DATABASE_URL": "libsql://db.turso.io", "TURSO_AUTH_TOKEN": "tok"}
    )
    assert cfg.mode == "remote"
    assert cfg.auth_token == "tok"
    assert "remote Turso" in cfg.describe


def test_embedded_replica_when_sync_truthy():
    cfg = DbConfig.from_env(
        {
            "TURSO_DATABASE_URL": "libsql://db.turso.io",
            "TURSO_AUTH_TOKEN": "tok",
            "INVARIEX_DB_SYNC": "true",
        }
    )
    assert cfg.mode == "embedded-replica"
    assert cfg.embedded_replica is True
    assert "embedded replica" in cfg.describe


def test_sync_without_url_stays_local():
    cfg = DbConfig.from_env({"INVARIEX_DB_SYNC": "1"})
    assert cfg.mode == "local"


def test_settings_llm_availability():
    assert Settings.from_env({}).llm_available is False
    assert Settings.from_env({"ANTHROPIC_API_KEY": "sk-x"}).llm_available is True


def test_settings_model_override():
    assert Settings.from_env({"INVARIEX_MODEL": "claude-x"}).model == "claude-x"
