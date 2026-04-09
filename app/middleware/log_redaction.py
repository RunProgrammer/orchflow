import json
import logging
from typing import Callable
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("orchflow")

# Headers to fully redact from logs
SENSITIVE_HEADERS = {
    "x-api-key",
    "authorization",
    "cookie",
    "set-cookie",
}

# JSON body keys whose values should be redacted
SENSITIVE_BODY_KEYS = {
    "api_key",
    "password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "private_key",
    "client_secret",
}


def redact_headers(headers: dict) -> dict:
    return {
        k: "***REDACTED***" if k.lower() in SENSITIVE_HEADERS else v
        for k, v in headers.items()
    }


def redact_body(body: dict) -> dict:
    """Recursively redact sensitive keys from a dict."""
    result = {}
    for k, v in body.items():
        if k.lower() in SENSITIVE_BODY_KEYS:
            result[k] = "***REDACTED***"
        elif isinstance(v, dict):
            result[k] = redact_body(v)
        elif isinstance(v, list):
            result[k] = [
                redact_body(item) if isinstance(item, dict) else item
                for item in v
            ]
        else:
            result[k] = v
    return result


class LogRedactionMiddleware(BaseHTTPMiddleware):
    """
    Middleware that logs requests with sensitive fields redacted.
    Does NOT modify the actual request/response — only affects logging.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Log request with redacted headers (only for non-health endpoints)
        if request.url.path not in ("/health", "/docs", "/openapi.json"):
            safe_headers = redact_headers(dict(request.headers))
            logger.debug(
                f"→ {request.method} {request.url.path} | "
                f"headers: {safe_headers}"
            )

        response = await call_next(request)
        return response


# ── Uvicorn access log filter ─────────────────────────────────────────────────

class SensitiveDataFilter(logging.Filter):
    """
    Applied to uvicorn.access logger to strip API keys from access log lines.
    Uvicorn access logs include query strings and sometimes headers —
    this catches any accidental leakage.
    """

    PATTERNS = [
        "x-api-key",
        "authorization",
        "api_key",
        "Bearer ",
        "orch_",          # our API key prefix
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        msg = str(record.getMessage())
        for pattern in self.PATTERNS:
            if pattern.lower() in msg.lower():
                # Replace the entire log line rather than try to redact inline
                record.msg = record.msg.replace(
                    record.getMessage(),
                    f"[REDACTED - contained sensitive pattern '{pattern}']"
                )
                record.args = ()
                break
        return True


def setup_log_redaction():
    """
    Call once at startup to attach the filter to uvicorn's access logger.
    Called from main.py lifespan.
    """
    for logger_name in ("uvicorn.access", "uvicorn", "fastapi"):
        log = logging.getLogger(logger_name)
        log.addFilter(SensitiveDataFilter())