"""API settings: a validated log level, and nothing secret."""

import logging

import pytest
from pydantic import ValidationError

from aemet_antarctic.settings import ApiSettings, LogLevel
from tests.helpers import clear_environment


@pytest.fixture(autouse=True)
def empty_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_environment(monkeypatch)


def test_log_level_defaults_to_info() -> None:
    assert ApiSettings().log_level is LogLevel.INFO


def test_log_level_accepts_any_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "info")

    assert ApiSettings().log_level is LogLevel.INFO


def test_log_level_rejects_unknown_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")

    with pytest.raises(ValidationError, match="log_level"):
        ApiSettings()


def test_aemet_key_never_reaches_api_settings(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AEMET_API_KEY", "secret-value")
    caplog.set_level(logging.DEBUG)

    settings = ApiSettings()

    assert "secret-value" not in repr(settings) + str(settings.model_dump()) + caplog.text
    assert not any("key" in field for field in ApiSettings.model_fields)
