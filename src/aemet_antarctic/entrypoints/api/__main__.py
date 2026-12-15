"""Serve the API: `python -m aemet_antarctic.entrypoints.api`."""

import uvicorn

from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.logging import configure_logging
from aemet_antarctic.settings import ApiSettings


def main() -> None:
    """Read the settings once, log JSON and serve on port 8000."""
    settings = ApiSettings()
    configure_logging(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",  # noqa: S104  # inside the container; compose publishes it on 127.0.0.1 only
        port=8000,
        log_level=settings.log_level.lower(),
        log_config=None,  # uvicorn's lines go through the JSON handler configured above
        access_log=False,  # the request middleware writes the one line per request
    )


if __name__ == "__main__":
    main()
