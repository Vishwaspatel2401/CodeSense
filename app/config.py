from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class TestingConfig(BaseModel):
    command: str = Field(default="pytest -q")


class SandboxConfig(BaseModel):
    image: str = Field(default="python:3.12-slim")
    setup_command: str | None = Field(default=None)
    timeout_seconds: int = Field(default=300, ge=1)
    memory_limit_mb: int = Field(default=1024, ge=128)
    cpu_limit: float = Field(default=1.0, gt=0)
    network_enabled: bool = Field(default=False)
    cleanup_after_run: bool = Field(default=True)


class FileConfig(BaseModel):
    testing: TestingConfig = Field(default_factory=TestingConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)


class Settings(BaseSettings):
    environment: str = Field(default="development", alias="ENVIRONMENT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_file: str = Field(default="logs/codesense.log", alias="LOG_FILE")
    trusted_mode: bool = Field(default=True, alias="TRUSTED_MODE")
    github_token: SecretStr | None = Field(default=None, alias="GITHUB_TOKEN")
    github_app_id: int | None = Field(default=None, alias="GITHUB_APP_ID")
    github_app_private_key: str | None = Field(default=None, alias="GITHUB_APP_PRIVATE_KEY")
    openrouter_api_key: SecretStr | None = Field(default=None, alias="OPENROUTER_API_KEY")
    model_name: str = Field(
        default="openrouter/deepseek/deepseek-coder", alias="MODEL_NAME"
    )
    max_prompt_pr_diff: int = Field(default=80_000, ge=1000, alias="MAX_PROMPT_PR_DIFF")
    max_prompt_stack: int = Field(default=8_000, ge=1000, alias="MAX_PROMPT_STACK")
    job_storage_path: str = Field(
        default="assets/storage.json",
        alias="JOB_STORAGE_PATH",
        description="JSON file for persisted job history (POC).",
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
