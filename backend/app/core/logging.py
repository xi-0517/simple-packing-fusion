"""Application logging.

Two concerns this module addresses:

1. **Correlation.** Every request gets a ``request_id`` (the HTTP middleware
   assigns or honours ``X-Request-ID``) and log lines carry it, so a user report
   can be traced through the API and the worker.
2. **Not leaking documents.** Freight documents contain customer names,
   addresses, phone numbers and shipment values. Log records here are structural
   (ids, counts, codes, timings) and never include extracted values or raw
   document text. ``describe_value`` exists so callers can log a *shape* instead
   of a value when they need to debug a parse without printing business data.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

_CONFIGURED = False

LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"


def configure_logging(level: str = "INFO") -> None:
    """Install a single stdout handler. Idempotent."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt="%Y-%m-%dT%H:%M:%S"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # Access logs are noisy and duplicate uvicorn's own output.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)


def describe_value(value: Any) -> str:
    """Describe a value's *shape* without revealing it.

    Use this when investigating a parse failure: it answers "was it empty / a
    number / long text?" without writing customer data into a log file.
    """
    if value is None:
        return "none"
    text = str(value)
    if not text:
        return "empty"
    kind = "numeric" if text.replace(",", "").replace(".", "", 1).lstrip("-+").isdigit() else "text"
    return f"{kind}(len={len(text)})"


def log_extra(request_id: str | None = None, **fields: Any) -> dict[str, Any]:
    """Build a ``logging`` ``extra`` mapping with a correlation id."""
    payload: dict[str, Any] = {"request_id": request_id or "-"}
    payload.update(fields)
    return {"extra": payload}
