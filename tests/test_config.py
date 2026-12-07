from pathlib import Path

from invariex.config import DbConfig, Settings


def test_default_path_is_a_directory_of_job_files():
    cfg = DbConfig.from_env({})
    assert cfg.path.endswith("jobs")
    assert "job files" in cfg.describe


def test_home_env_moves_the_job_dir():
    assert DbConfig.from_env({"INVARIEX_HOME": "/x/y"}).path == str(Path("/x/y") / "jobs")


def test_settings_llm_availability():
    assert Settings.from_env({}).llm_available is False
    assert Settings.from_env({"ANTHROPIC_API_KEY": "sk-x"}).llm_available is True


def test_settings_model_override():
    assert Settings.from_env({"INVARIEX_MODEL": "claude-x"}).model == "claude-x"
