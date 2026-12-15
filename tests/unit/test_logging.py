"""Log records become single-line JSON with UTC times, whatever the server's zone."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from aemet_antarctic.logging import configure_logging


@pytest.mark.usefixtures("every_server_zone", "restored_root_logger")
def test_records_are_single_line_json_in_utc(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("DEBUG")
    log = logging.getLogger("probe")
    before = datetime.now(UTC)

    # Extras named like the reserved keys must not replace them.
    log.debug("first\nline", extra={"station": "89064", "time": "local", "level": 7})
    try:
        raise ValueError("broken")
    except ValueError:
        log.exception("failed")
    after = datetime.now(UTC)

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    first, second = (json.loads(line) for line in lines)
    assert (first["level"], first["logger"], first["message"]) == ("DEBUG", "probe", "first\nline")
    assert first["station"] == "89064"
    assert first["time"].endswith(("+00:00", "Z"))
    assert first["time"] != "local"
    assert "exc_info" not in first
    assert second["level"] == "ERROR"
    assert second["time"].endswith(("+00:00", "Z"))
    # The real instant, not the server's wall clock labelled UTC (13 hours off in Auckland).
    slack = timedelta(seconds=1)
    for line in (first, second):
        assert before - slack <= datetime.fromisoformat(line["time"]) <= after + slack
    assert "Traceback" in second["exc_info"]
    assert "ValueError: broken" in second["exc_info"]


@pytest.mark.usefixtures("restored_root_logger")
def test_uvicorn_coloured_copy_of_the_message_is_left_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")

    logging.getLogger("uvicorn.error").info(
        "Started server process [%d]", 7, extra={"color_message": "\x1b[36m%d\x1b[0m", "pid": 7}
    )

    line = json.loads(capsys.readouterr().out)
    assert line["message"] == "Started server process [7]"
    assert line["pid"] == 7
    assert "color_message" not in line
