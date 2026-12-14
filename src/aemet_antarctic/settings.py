"""Settings read from the environment once, in each command's `main`, and passed down."""

import re
from datetime import date
from enum import StrEnum
from typing import Final

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MONTH: Final = re.compile(r"([0-9]{4})-([0-9]{2})")
# AEMET's Antarctic history starts in June 1988; the month after the last must still be a date.
EARLIEST_HISTORY: Final = date(1988, 6, 1)
LATEST_HISTORY: Final = date(9999, 11, 1)
MAX_RAW_LIMIT_DAYS: Final = 31  # the design's raw limit; raw rows are read whole into memory


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class ApiSettings(BaseSettings):
    """The API's settings. It never holds the AEMET key: only the sync reads `AEMET_API_KEY`."""

    model_config = SettingsConfigDict(frozen=True)

    log_level: LogLevel = LogLevel.INFO
    database_url: SecretStr
    # The first supported month, `HISTORY_START=YYYY-MM`.
    history_start: date = Field(date(2005, 1, 1), ge=EARLIEST_HISTORY, le=LATEST_HISTORY)
    raw_limit_days: int = Field(31, ge=1, le=MAX_RAW_LIMIT_DAYS)

    @field_validator("history_start", mode="before")
    @classmethod
    def _month(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        if not (match := MONTH.fullmatch(value)):
            raise ValueError("expected a month as YYYY-MM")
        return date(int(match[1]), int(match[2]), 1)

    @field_validator("log_level", mode="before")
    @classmethod
    def _any_case(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


class MigrationSettings(BaseSettings):
    """The migration command's settings: the database it migrates."""

    model_config = SettingsConfigDict(frozen=True)

    database_url: SecretStr
