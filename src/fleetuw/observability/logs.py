"""Log setup for every entrypoint. Uvicorn only configures its own loggers, so ours need this.

Every record carries the current OTel ``trace_id``/``span_id`` (``-`` outside a span), so a log
line leads straight to its trace in the telemetry bucket.
"""

import logging

from opentelemetry import trace

_FORMAT = "%(asctime)s %(levelname)s %(name)s [trace=%(trace_id)s] %(message)s"
_HANDLER_NAME = "fleetuw-stderr"


class TraceContextFilter(logging.Filter):
    """Stamps ``trace_id`` and ``span_id`` (hex) on each record; never drops one."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            record.trace_id = format(ctx.trace_id, "032x")
            record.span_id = format(ctx.span_id, "016x")
        else:
            record.trace_id = record.span_id = "-"
        return True


def configure(level: str = "INFO") -> None:
    """Send `fleetuw.*` logs to stderr at `level`. Safe to call more than once."""
    logger = logging.getLogger("fleetuw")
    logger.setLevel(level.upper())
    if not any(h.get_name() == _HANDLER_NAME for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.set_name(_HANDLER_NAME)
        handler.addFilter(TraceContextFilter())
        handler.setFormatter(logging.Formatter(_FORMAT))
        logger.addHandler(handler)
