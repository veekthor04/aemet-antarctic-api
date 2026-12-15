"""Logging for every command: one JSON object per line on stdout, in UTC.

Hand-written with the standard library (D40): no new dependency for a few lines of formatting.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Final, override

# A record's own attributes; anything else on it was passed with `extra=` and becomes a key.
STANDARD_ATTRIBUTES: Final = frozenset(logging.makeLogRecord({}).__dict__) | {"message"}


class JsonFormatter(logging.Formatter):
    """A record as one line of JSON: time, level, logger, message, its extras and any traceback."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        # Extras first, so one named like a reserved key can never replace it (`logging` itself
        # refuses extras named like a record attribute, `exc_info` included).
        entry = {k: v for k, v in record.__dict__.items() if k not in STANDARD_ATTRIBUTES}
        entry |= {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)  # escapes newlines, so a record stays one line


def configure_logging(level: str) -> None:
    """Send the root logger's records to stdout as JSON lines at `level`, replacing its handlers."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # Alembic logs its setup at INFO each time readiness reads the schema's revision.
    logging.getLogger("alembic").setLevel(logging.WARNING)
