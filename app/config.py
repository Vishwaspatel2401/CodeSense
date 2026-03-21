from __future__ import annotations

import logging
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class TestingConfig(BaseModel):
    command: str = Field(default="python -m pytest -q")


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
        default="openai/gpt-4.1", alias="MODEL_NAME"
    )
    max_prompt_pr_diff: int = Field(default=80_000, ge=1000, alias="MAX_PROMPT_PR_DIFF")
    max_prompt_stack: int = Field(default=8_000, ge=1000, alias="MAX_PROMPT_STACK")
    job_storage_path: str = Field(
        default="assets/storage.json",
        alias="JOB_STORAGE_PATH",
        description="JSON file for persisted job history (POC).",
    )
    stream_log_max_chars: int = Field(
        default=500_000,
        ge=12_000,
        alias="STREAM_LOG_MAX_CHARS",
        description="Max characters of sandbox stdout/stderr kept for API/SSE (raised for full UI logs).",
    )
    force_demo_patch: bool = Field(default=False, alias="FORCE_DEMO_PATCH")
    demo_patch_file: str = Field(default="assets/demo.patch", alias="DEMO_PATCH_FILE")
    agent_io_log_enabled: bool = Field(default=False, alias="AGENT_IO_LOG_ENABLED")
    agent_io_log_file: str = Field(default="logs/agent_io.log", alias="AGENT_IO_LOG_FILE")
    agent_io_log_max_chars: int = Field(default=12000, ge=1000, alias="AGENT_IO_LOG_MAX_CHARS")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


logger = logging.getLogger("codesense.config")


def load_file_config(config_path: str = "codesense.yaml") -> FileConfig:
    path = Path(config_path)
    if not path.exists():
        return FileConfig()

    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return FileConfig.model_validate(loaded)


def merge_file_config_from_raw(base: FileConfig, raw: dict) -> FileConfig:
    """
    Deep-merge repo YAML onto base so omitted keys keep base values.
    Used for per-repo codesense.yaml checked out with the PR.
    """
    out = base.model_dump()
    if "testing" in raw and isinstance(raw["testing"], dict):
        out["testing"] = {**out["testing"], **raw["testing"]}
    if "sandbox" in raw and isinstance(raw["sandbox"], dict):
        out["sandbox"] = {**out["sandbox"], **raw["sandbox"]}
    return FileConfig.model_validate(out)


def resolve_codesense_yaml_from_workdir(
    workdir: Path, base: FileConfig
) -> tuple[FileConfig, dict | None]:
    """
    Load ``codesense.yaml`` from a cloned repo directory (PR head + patch applied).

    Returns merged config and the raw YAML dict (or None if file missing).
    """
    path = workdir / "codesense.yaml"
    if not path.is_file():
        return base, None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            logger.warning(
                "codesense.yaml must be a mapping; ignoring",
                extra={"path": str(path)},
            )
            return base, None
        merged = merge_file_config_from_raw(base, raw)
        return merged, raw
    except Exception as exc:
        logger.warning(
            "Failed to parse codesense.yaml; using base config only",
            extra={"path": str(path), "error": str(exc)},
        )
        return base, None


def explicit_testing_command_in_raw(raw: dict | None) -> bool:
    return bool(
        raw
        and isinstance(raw.get("testing"), dict)
        and "command" in raw["testing"]
    )


def explicit_sandbox_image_in_raw(raw: dict | None) -> bool:
    return bool(
        raw
        and isinstance(raw.get("sandbox"), dict)
        and "image" in raw["sandbox"]
    )


settings = Settings()
file_config = load_file_config()
