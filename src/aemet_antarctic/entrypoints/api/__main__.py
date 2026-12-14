"""Serve the API: `python -m aemet_antarctic.entrypoints.api`."""

import uvicorn

from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.settings import ApiSettings


def main() -> None:
    """Read the settings once and serve on port 8000."""
    settings = ApiSettings()
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",  # noqa: S104  # inside the container; compose publishes it on 127.0.0.1 only
        port=8000,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
