import contextvars
import json
import logging
import math
import re
import sys
import traceback
from datetime import datetime, timezone
from enum import Enum
from urllib.parse import urlsplit

ALLOWED_FIELDS = frozenset(
    {
        "correlation_id",
        "method",
        "route",
        "status_code",
        "duration_ms",
        "job_id",
        "retry_count",
        "openai_request_id",
        "error_category",
        "operation",
        "retry_after",
        "webhook_type",
        "error_type",
        "config_error",
        "traceback",
    }
)
REDACTED_UVICORN_MESSAGE = "Uvicorn server record."
# Uvicorn lifecycle messages are rendered only when they exactly match a known template
# and their arguments have the expected safe types; anything else stays redacted.
_UVICORN_STATIC_MESSAGES = frozenset(
    {
        "Waiting for application startup.",
        "Application startup complete.",
        "Application startup failed. Exiting.",
        "Waiting for application shutdown.",
        "Application shutdown complete.",
        "Application shutdown failed. Exiting.",
        "ASGI 'lifespan' protocol appears unsupported.",
        "Shutting down",
        "Waiting for connections to close. (CTRL+C to force quit)",
        "Waiting for background tasks to complete. (CTRL+C to force quit)",
        "Received SIGINT, exiting.",
        "Received SIGTERM, exiting.",
    }
)
_UVICORN_PROCESS_MESSAGES = frozenset({"Started server process [%d]", "Finished server process [%d]"})
_UVICORN_LISTEN_MESSAGES = frozenset(
    {
        "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)",
        "Uvicorn running on %s://[%s]:%d (Press CTRL+C to quit)",
    }
)
_UVICORN_ENV_FILE_MESSAGE = "Loading environment from '%s'"
_SAFE_HOST = re.compile(r"[A-Za-z0-9.:_-]{1,253}")
_SAFE_PATH = re.compile(r"[A-Za-z0-9._/\\:-]{1,255}")
_correlation_id = contextvars.ContextVar("correlation_id", default=None)
_MISSING = object()
_APPLICATION_EVENT_MARKER = object()


def _is_production_stream_handler(handler: logging.Handler) -> bool:
    stream = getattr(handler, "stream", None)
    return isinstance(handler, logging.StreamHandler) and (stream is sys.stdout or stream is sys.stderr)


def _safe(value):
    if isinstance(value, Enum):
        value = value.value
    if value is None:
        return _MISSING
    if isinstance(value, bool | str | int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return _MISSING


def _timestamp(created: float | None = None) -> str:
    value = (
        datetime.fromtimestamp(created, timezone.utc)
        if isinstance(created, int | float)
        else datetime.now(timezone.utc)
    )
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def safe_traceback(error: BaseException) -> str:
    """Frame locations plus the exception type; source lines, the exception message and locals are omitted."""
    frames = "".join(
        f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
        for frame in traceback.extract_tb(error.__traceback__)
    )
    return f"Traceback (most recent call last):\n{frames}{type(error).__name__} (message redacted)"


def _uvicorn_message(record: logging.LogRecord) -> str:
    message, args = record.msg, record.args
    if isinstance(message, str):
        if message in _UVICORN_STATIC_MESSAGES and not args:
            return message
        if message in _UVICORN_PROCESS_MESSAGES and len(args) == 1 and type(args[0]) is int:
            return message % args
        if (
            message in _UVICORN_LISTEN_MESSAGES
            and len(args) == 3
            and args[0] in {"http", "https"}
            and isinstance(args[1], str)
            and _SAFE_HOST.fullmatch(args[1])
            and type(args[2]) is int
        ):
            return message % args
        if (
            message == _UVICORN_ENV_FILE_MESSAGE
            and len(args) == 1
            and isinstance(args[0], str)
            and _SAFE_PATH.fullmatch(args[0])
        ):
            return message % args
    if isinstance(message, OSError) and type(message.errno) is int and isinstance(message.strerror, str):
        return f"Could not start server socket: [Errno {message.errno}] {message.strerror}"
    return REDACTED_UVICORN_MESSAGE


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        try:
            payload = {
                "timestamp": _timestamp(record.created),
                "level": record.levelname.lower(),
                "event": "third_party_log",
                "logger": record.name,
            }
            if record.name == "uvicorn.access":
                _, method, target, _, status_code = record.args
                payload.update(
                    event="uvicorn_access",
                    method=str(method),
                    route=urlsplit(str(target)).path,
                    status_code=int(status_code),
                )
            elif record.name in {"uvicorn", "uvicorn.error"}:
                payload.update(event="uvicorn_server", message=_uvicorn_message(record))
                if record.exc_info and isinstance(record.exc_info[1], BaseException):
                    payload.update(
                        error_type=type(record.exc_info[1]).__name__,
                        traceback=safe_traceback(record.exc_info[1]),
                    )
            elif getattr(record, "_wrapper_application_event", None) is _APPLICATION_EVENT_MARKER:
                event = getattr(record, "event", None)
                if not isinstance(event, str) or not event:
                    raise ValueError("invalid application event")
                payload["event"] = event
                for field in ALLOWED_FIELDS:
                    value = _safe(getattr(record, field, None))
                    if value is not _MISSING:
                        payload[field] = value
            else:
                payload["message"] = "Third-party log record."
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except Exception:
            return json.dumps(
                {
                    "timestamp": _timestamp(),
                    "level": "error",
                    "event": "logging_error",
                    "logger": "logging",
                },
                separators=(",", ":"),
                allow_nan=False,
            )


def bind_correlation_id(value: str):
    return _correlation_id.set(value)


def reset_correlation_id(token) -> None:
    _correlation_id.reset(token)


def log_event(logger: logging.Logger, level: int, event: str, **fields: object) -> None:
    extras = {"event": event, "_wrapper_application_event": _APPLICATION_EVENT_MARKER}
    correlation_id = fields.pop("correlation_id", None) or _correlation_id.get()
    if correlation_id is not None:
        fields["correlation_id"] = correlation_id
    for name, raw in fields.items():
        if name in ALLOWED_FIELDS:
            value = _safe(raw)
            if value is not _MISSING:
                extras[name] = value
    try:
        logger.log(level, event, extra=extras)
    except Exception:
        return


def configure_logging(level: str) -> None:
    numeric_level = logging.getLevelNamesMapping().get(str(level).strip().upper(), logging.INFO)
    formatter = JsonFormatter()
    root = logging.getLogger()
    root.setLevel(numeric_level)
    managed = next(
        (
            handler
            for handler in root.handlers
            if isinstance(handler, logging.StreamHandler) and getattr(handler, "wrapper_json_handler", False)
        ),
        None,
    )
    if managed is None:
        managed = next((handler for handler in root.handlers if _is_production_stream_handler(handler)), None)
        if managed is None:
            managed = logging.StreamHandler(sys.stdout)
            root.addHandler(managed)
    for handler in list(root.handlers):
        if handler is not managed and (
            getattr(handler, "wrapper_json_handler", False) or _is_production_stream_handler(handler)
        ):
            root.removeHandler(handler)
    managed.stream = sys.stdout
    managed.wrapper_json_handler = True
    managed.setLevel(numeric_level)
    managed.setFormatter(formatter)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.setLevel(numeric_level)
        logger.propagate = True
