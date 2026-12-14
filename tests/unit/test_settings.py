"""API settings: validated values, and the database URL never shown."""

import logging
from datetime import date

import pytest
from pydantic import ValidationError

from aemet_antarctic.settings import ApiSettings, LogLevel
from tests.helpers import clear_environment

DATABASE_URL = "postgresql+psycopg://user:password@db:5432/store"


@pytest.fixture(autouse=True)
def empty_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the one setting the API requires."""
    clear_environment(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)


def test_log_level_defaults_to_info() -> None:
    assert ApiSettings().log_level is LogLevel.INFO


def test_log_level_accepts_any_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "info")

    assert ApiSettings().log_level is LogLevel.INFO


def test_log_level_rejects_unknown_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")

    with pytest.raises(ValidationError, match="log_level"):
        ApiSettings()


def test_store_and_range_settings_have_their_defaults() -> None:
    settings = ApiSettings()

    assert settings.database_url.get_secret_value() == DATABASE_URL
    assert (settings.history_start, settings.raw_limit_days) == (date(2005, 1, 1), 31)


def test_history_start_is_read_as_a_month(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HISTORY_START", "2025-01")
    monkeypatch.setenv("RAW_LIMIT_DAYS", "7")

    settings = ApiSettings()

    assert (settings.history_start, settings.raw_limit_days) == (date(2025, 1, 1), 7)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HISTORY_START", "2025-1"),
        ("HISTORY_START", "2025-13"),
        ("HISTORY_START", "2025-01-15"),
        ("HISTORY_START", "0001-01"),
        ("HISTORY_START", "1988-05"),
        ("HISTORY_START", "9999-12"),
        ("RAW_LIMIT_DAYS", "0"),
        ("RAW_LIMIT_DAYS", "32"),
        ("RAW_LIMIT_DAYS", "1000000000"),
    ],
)
def test_malformed_range_setting_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=name.lower()):
        ApiSettings()


@pytest.mark.parametrize(
    ("name", "value"),
    [("HISTORY_START", "1988-06"), ("HISTORY_START", "9999-11"), ("RAW_LIMIT_DAYS", "31")],
)
def test_range_settings_at_their_bounds_are_accepted(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    ApiSettings()


def test_database_url_is_never_shown() -> None:
    assert "password" not in repr(ApiSettings())


def test_aemet_key_never_reaches_api_settings(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AEMET_API_KEY", "secret-value")
    caplog.set_level(logging.DEBUG)

    settings = ApiSettings()

    assert "secret-value" not in repr(settings) + str(settings.model_dump()) + caplog.text
    assert not any("key" in field for field in ApiSettings.model_fields)
