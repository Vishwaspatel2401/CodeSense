from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class TestingConfig(BaseModel):
    command: str = Field(default="pytest -q")


class FileConfig(BaseModel):
    testing: TestingConfig = Field(default_factory=TestingConfig)


class Settings(BaseSettings):
    environment: str = Field(default="development", alias="ENVIRONMENT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_file: str = Field(default="logs/codesense.log", alias="LOG_FILE")
    trusted_mode: bool = Field(default=True, alias="TRUSTED_MODE")
    github_token: SecretStr | None = Field(default=None, alias="GITHUB_TOKEN")
    model_name: str = Field(
        default="openrouter/deepseek/deepseek-coder", alias="MODEL_NAME"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def load_file_config(config_path: str = "codesense.yaml") -> FileConfig:
    path = Path(config_path)
    if not path.exists():
        return FileConfig()

    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return FileConfig.model_validate(loaded)


settings = Settings()
file_config = load_file_config()
