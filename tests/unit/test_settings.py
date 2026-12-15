"""API and sync settings: validated values, and the database URL and AEMET key never shown."""

import logging
from datetime import date

import pytest
from pydantic import ValidationError

from aemet_antarctic.settings import ApiSettings, LogLevel, SyncSettings, parse_month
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


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HOURLY_LIMIT_DAYS", "0"),
        ("HOURLY_LIMIT_DAYS", "367"),
        ("DAILY_LIMIT_DAYS", "0"),
        ("DAILY_LIMIT_DAYS", "3654"),
    ],
)
def test_aggregate_limits_are_bounded(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=name.lower()):
        ApiSettings()


def test_aggregate_limits_default_to_the_designs_and_can_be_lowered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = ApiSettings()
    monkeypatch.setenv("HOURLY_LIMIT_DAYS", "7")
    monkeypatch.setenv("DAILY_LIMIT_DAYS", "1")

    lowered = ApiSettings()

    assert (defaults.hourly_limit_days, defaults.daily_limit_days) == (366, 3653)
    assert (lowered.hourly_limit_days, lowered.daily_limit_days) == (7, 1)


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


SYNC_KEY = "sync-key-not-real"


@pytest.fixture
def sync_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the sync requires: the database and the AEMET key."""
    monkeypatch.setenv("AEMET_API_KEY", SYNC_KEY)


@pytest.mark.usefixtures("sync_environment")
def test_sync_settings_read_the_key_the_store_and_the_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HISTORY_START", "2025-10")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    settings = SyncSettings()

    assert settings.aemet_api_key.get_secret_value() == SYNC_KEY
    assert settings.database_url.get_secret_value() == DATABASE_URL
    assert (settings.history_start, settings.log_level) == (date(2025, 10, 1), LogLevel.DEBUG)
    assert SYNC_KEY not in repr(settings) + str(settings.model_dump())


def test_sync_settings_require_the_key() -> None:
    with pytest.raises(ValidationError, match="aemet_api_key"):
        SyncSettings()


def test_sync_settings_refuse_an_empty_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEMET_API_KEY", "")

    with pytest.raises(ValidationError, match="aemet_api_key"):
        SyncSettings()


@pytest.mark.usefixtures("sync_environment")
@pytest.mark.parametrize("value", ["2025-10-15", "2025-13", "1988-05", "9999-12"])
@pytest.mark.parametrize("settings_class", [ApiSettings, SyncSettings])
def test_history_start_rule_is_shared(
    monkeypatch: pytest.MonkeyPatch, settings_class: type[ApiSettings | SyncSettings], value: str
) -> None:
    monkeypatch.setenv("HISTORY_START", value)

    with pytest.raises(ValidationError, match="history_start"):
        settings_class()


def test_parse_month_reads_one_month() -> None:
    assert parse_month("2025-10") == date(2025, 10, 1)


@pytest.mark.parametrize("text", ["2025-13", "2025-00", "25-10", "2025-10-01", " 2025-10"])
def test_parse_month_refuses_anything_else(text: str) -> None:
    with pytest.raises(ValueError, match="YYYY-MM"):
        parse_month(text)


SECRET_DATABASE_URL = "postgresql+psycopg://u:fake-pw@db/s"  # noqa: S105  # made up; short, so pydantic shows it whole


@pytest.mark.parametrize(
    ("missing", "secret"),
    [("DATABASE_URL", SYNC_KEY), ("AEMET_API_KEY", "fake-pw")],
)
def test_refused_sync_settings_never_show_a_secret(
    monkeypatch: pytest.MonkeyPatch, missing: str, secret: str
) -> None:
    # A missing field's error would otherwise quote every value read, the other secret included.
    monkeypatch.setenv("DATABASE_URL", SECRET_DATABASE_URL)
    monkeypatch.setenv("AEMET_API_KEY", SYNC_KEY)
    monkeypatch.delenv(missing)

    with pytest.raises(ValidationError, match=missing.lower()) as refused:
        SyncSettings()

    assert secret not in str(refused.value)
