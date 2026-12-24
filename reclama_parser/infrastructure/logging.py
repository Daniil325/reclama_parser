"""Structured diagnostics for local stdio processes."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Only event names and deliberately selected scalar fields enter logs.
        fields = getattr(record, "event_fields", None)
        entry = {
            "timestamp": datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat(),
            "component": record.name,
            "level": record.levelname.lower(),
            "event": record.getMessage()
            if fields is not None
            else "library_diagnostic",
        }
        if fields is not None:
            entry.update(fields)
        return json.dumps(entry, ensure_ascii=False)


def configure_logging() -> None:
    """Write application diagnostics as JSON on stderr."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def log_event(
    logger: logging.Logger, level: int, event: str, **fields: object
) -> None:
    """Emit an event with safe, explicitly chosen context."""
    logger.log(level, event, extra={"event_fields": fields})
