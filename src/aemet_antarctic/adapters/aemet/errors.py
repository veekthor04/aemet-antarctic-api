"""Typed AEMET failures the sync can act on. Messages never hold the API key or a signed link."""

from datetime import timedelta


class AemetError(Exception):
    """Base for every AEMET failure; `retry_after` is the longest wait AEMET asked for, if any."""

    def __init__(self, message: str, retry_after: timedelta | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AemetAuthError(AemetError):
    """The API key is missing or rejected."""


class AemetRateLimitedError(AemetError):
    """AEMET asked us to slow down."""


class AemetUnavailableError(AemetError):
    """AEMET timed out, could not be reached or answered with a server error."""


class AemetContractError(AemetError):
    """AEMET sent something that breaks the recorded contract."""
