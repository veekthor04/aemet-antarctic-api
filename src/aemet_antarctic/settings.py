"""Settings read from the environment once, in each command's `main`, and passed down."""

from enum import StrEnum

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class ApiSettings(BaseSettings):
    """The API's settings. Nothing secret: only the sync reads `AEMET_API_KEY`."""

    model_config = SettingsConfigDict(frozen=True)

    log_level: LogLevel = LogLevel.INFO

    @field_validator("log_level", mode="before")
    @classmethod
    def _any_case(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


class MigrationSettings(BaseSettings):
    """The migration command's settings: the database it migrates."""

    model_config = SettingsConfigDict(frozen=True)

    database_url: SecretStr
