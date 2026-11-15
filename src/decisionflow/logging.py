"""Structured operational logging with an explicit field allowlist."""

import json
import logging
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        for name in (
            "request_id",
            "method",
            "route",
            "status",
            "duration_ms",
            "error_type",
            "job_id",
            "project_id",
            "attempt",
        ):
            if hasattr(record, name):
                data[name] = getattr(record, name)
        # Exception messages/tracebacks may contain credentials or request data.
        return json.dumps(data)


def configure_logging() -> None:
    """Configure only our logger; repeated app creation does not duplicate handlers."""
    logger = logging.getLogger("decisionflow")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
