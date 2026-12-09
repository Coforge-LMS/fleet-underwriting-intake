"""Telemetry bootstrap for the API process.

``configure_telemetry`` builds one TracerProvider and one LoggerProvider, both exporting OTLP to
the collector, which writes them to the MinIO ``telemetry`` bucket. ``fleetuw.*`` log records
reach OTel through a ``LoggingHandler``, carrying the trace and span ids of the current span.

Without ``OTEL_EXPORTER_OTLP_ENDPOINT`` telemetry is off: nothing global is set, every tracer
stays the OTel API no-op, and logs go to stderr only.
"""

import logging
from dataclasses import dataclass
from typing import Any

from opentelemetry import _logs, trace
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from fleetuw import __version__
from fleetuw.config.settings import Settings

log = logging.getLogger("fleetuw.observability")

_OTEL_HANDLER_NAME = "fleetuw-otel"
_instrumented = False


@dataclass
class Telemetry:
    """The process's providers; both ``None`` when telemetry is off."""

    tracer_provider: TracerProvider | None = None
    logger_provider: LoggerProvider | None = None

    @property
    def enabled(self) -> bool:
        return self.tracer_provider is not None

    def shutdown(self) -> None:
        """Flush and stop the exporters (SIGTERM path); a no-op when disabled."""
        if self.tracer_provider is not None:
            self.tracer_provider.shutdown()
        if self.logger_provider is not None:
            self.logger_provider.shutdown()


def _resource(settings: Settings) -> Resource:
    return Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": __version__,
            "service.namespace": "fleetuw",
            "deployment.environment": settings.env,
        }
    )


def configure_telemetry(
    settings: Settings,
    *,
    span_exporter: SpanExporter | None = None,
    log_exporter: LogRecordExporter | None = None,
    set_global: bool = True,
) -> Telemetry:
    """Build the providers. ``span_exporter``/``log_exporter`` replace OTLP (tests).

    With ``set_global`` the providers become the OTel globals, ``fleetuw.*`` logs are bridged
    to OTel and httpx is instrumented, once per process.
    """
    endpoint = settings.otel_exporter_otlp_endpoint
    if endpoint is None and span_exporter is None:
        return Telemetry()

    if span_exporter is None or log_exporter is None:
        # Imported lazily: grpc is only loaded by processes that export.
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        span_exporter = span_exporter or OTLPSpanExporter(endpoint=endpoint, insecure=True)
        log_exporter = log_exporter or OTLPLogExporter(endpoint=endpoint, insecure=True)

    resource = _resource(settings)
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    if set_global:
        trace.set_tracer_provider(tracer_provider)
        _logs.set_logger_provider(logger_provider)
        _bridge_logs(logger_provider)
        _instrument_libraries()
        log.info("telemetry on: %s → %s", settings.otel_service_name, endpoint)
    return Telemetry(tracer_provider, logger_provider)


def _bridge_logs(logger_provider: LoggerProvider) -> None:
    """Send ``fleetuw.*`` records to OTel as well as stderr. Idempotent."""
    logger = logging.getLogger("fleetuw")
    if any(h.get_name() == _OTEL_HANDLER_NAME for h in logger.handlers):
        return
    # shortcut: the SDK's LoggingHandler is deprecated in favour of opentelemetry-instrumentation-
    # logging's; switch when the SDK drops it (it still exports the same records today).
    handler = LoggingHandler(logger_provider=logger_provider)
    handler.set_name(_OTEL_HANDLER_NAME)
    logger.addHandler(handler)


def _instrument_libraries() -> None:
    """httpx client spans (outbound HTTP, LLM calls included). Idempotent."""
    global _instrumented
    if _instrumented:
        return
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()
    _instrumented = True


def instrument_fastapi(app: Any) -> None:
    """Server spans for the FastAPI app; health checks are excluded."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz")
