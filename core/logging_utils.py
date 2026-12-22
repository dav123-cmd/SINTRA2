import json
import logging
from datetime import datetime, timezone

REDACT = ("password", "secret", "token", "api_key", "apikey", "authorization", "credential")


def redact(value, key=""):
    if any(w in key.lower() for w in REDACT):
        return "[redacted]"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, key) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Pass structured data as extra={"fields": {...}};
    values under keys that look like secrets are redacted."""

    def format(self, record):
        data = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname, "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            data["fields"] = redact(fields)
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def get_logger(name):
    return logging.getLogger(f"sintra.{name}")