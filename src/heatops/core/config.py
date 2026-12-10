from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "HeatOps Agent"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://heatops:change-me@localhost:5432/heatops"
    )
    temperature_provider: Literal["mock", "fortyguard"] = "mock"
    mock_provider_scenario: Literal[
        "direct_success",
        "async_success",
        "timeout_once_then_success",
        "terminal_failure",
        "invalid_credentials",
    ] = "direct_success"
    mock_provider_processing_polls: int = Field(default=1, ge=1, le=100)
    provider_max_attempts: int = Field(default=3, ge=1, le=5)
    provider_retry_base_seconds: float = Field(default=0.1, ge=0, le=10)
    fortyguard_api_key: SecretStr | None = None
    fortyguard_mcp_url: str = "https://tos-mcp.app.fortyguard.com/mcp"
    llm_api_key: SecretStr | None = None
    notification_mode: Literal["mock", "slack"] = "mock"
    slack_webhook_url: SecretStr | None = None
    internal_api_token: SecretStr | None = None

    @model_validator(mode="after")
    def validate_provider_credentials(self) -> Self:
        """Require provider credentials only when the provider needs them."""
        if self.temperature_provider == "fortyguard" and not self.fortyguard_api_key:
            raise ValueError("FORTYGUARD_API_KEY is required when TEMPERATURE_PROVIDER=fortyguard")
        if self.temperature_provider == "fortyguard" and not self.fortyguard_mcp_url.startswith(
            "https://"
        ):
            raise ValueError("FORTYGUARD_MCP_URL must use HTTPS")
        if self.notification_mode == "slack":
            webhook = self.slack_webhook_url
            if webhook is None or not webhook.get_secret_value().startswith(
                "https://hooks.slack.com/"
            ):
                raise ValueError(
                    "SLACK_WEBHOOK_URL must be a Slack HTTPS webhook when NOTIFICATION_MODE=slack"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached settings instance."""
    return Settings()
