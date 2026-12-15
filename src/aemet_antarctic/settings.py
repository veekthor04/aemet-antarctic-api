"""Settings read from the environment once, in each command's `main`, and passed down."""

import contextlib
import re
from datetime import date
from enum import StrEnum
from typing import Annotated, Final

from pydantic import BeforeValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

MONTH: Final = re.compile(r"([0-9]{4})-([0-9]{2})")
# AEMET's Antarctic history starts in June 1988; the month after the last must still be a date.
EARLIEST_HISTORY: Final = date(1988, 6, 1)
LATEST_HISTORY: Final = date(9999, 11, 1)
DEFAULT_HISTORY_START: Final = date(2005, 1, 1)
MAX_RAW_LIMIT_DAYS: Final = 31  # the design's raw limit; raw rows are read whole into memory
# The design's aggregate limits, which are also the ceilings: an operator may only lower them.
MAX_HOURLY_LIMIT_DAYS: Final = 366
MAX_DAILY_LIMIT_DAYS: Final = 3653  # daily and monthly


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


def parse_month(text: str) -> date:
    """The first day of a month written `YYYY-MM`, or `ValueError`."""
    if match := MONTH.fullmatch(text):
        with contextlib.suppress(ValueError):  # month 00 or 13: refused below with the format
            return date(int(match[1]), int(match[2]), 1)
    raise ValueError("expected a month as YYYY-MM")


def _month(value: object) -> object:
    return parse_month(value) if isinstance(value, str) else value


def _upper(value: object) -> object:
    return value.upper() if isinstance(value, str) else value


# Refusals name the field but never quote input values: they hold the key and the database password.
SETTINGS: Final = SettingsConfigDict(frozen=True, hide_input_in_errors=True)

# The first supported month, `HISTORY_START=YYYY-MM`; one rule for every command that reads it.
type HistoryStart = Annotated[
    date, BeforeValidator(_month), Field(ge=EARLIEST_HISTORY, le=LATEST_HISTORY)
]
type AnyCaseLogLevel = Annotated[LogLevel, BeforeValidator(_upper)]


class ApiSettings(BaseSettings):
    """The API's settings. It never holds the AEMET key: only the sync reads `AEMET_API_KEY`."""

    model_config = SETTINGS

    log_level: AnyCaseLogLevel = LogLevel.INFO
    database_url: SecretStr
    history_start: HistoryStart = DEFAULT_HISTORY_START
    raw_limit_days: int = Field(31, ge=1, le=MAX_RAW_LIMIT_DAYS)
    hourly_limit_days: int = Field(MAX_HOURLY_LIMIT_DAYS, ge=1, le=MAX_HOURLY_LIMIT_DAYS)
    daily_limit_days: int = Field(MAX_DAILY_LIMIT_DAYS, ge=1, le=MAX_DAILY_LIMIT_DAYS)


class SyncSettings(BaseSettings):
    """The sync's settings: the store it fills, the AEMET key and the history it covers."""

    model_config = SETTINGS

    log_level: AnyCaseLogLevel = LogLevel.INFO
    database_url: SecretStr
    aemet_api_key: SecretStr = Field(min_length=1)  # empty would fail only at the first fetch
    history_start: HistoryStart = DEFAULT_HISTORY_START


class MigrationSettings(BaseSettings):
    """The migration command's settings: the database it migrates."""

    model_config = SETTINGS

    database_url: SecretStr
