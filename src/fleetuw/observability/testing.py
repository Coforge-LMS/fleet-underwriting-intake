"""In-memory telemetry for tests: one process-wide provider pair, recording only on demand.

OTel allows the global providers to be set once per process, so ``install()`` sets them once.
Spans and log records are kept only while a test has ``recording`` on, so the rest of the
suite does not pile them up.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache

from opentelemetry.sdk._logs import ReadableLogRecord
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fleetuw.config.settings import Settings
from fleetuw.observability.setup import Telemetry, configure_telemetry


class _RecordingExporter(InMemorySpanExporter):
    def __init__(self) -> None:
        super().__init__()
        self.recording = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not self.recording:
            return SpanExportResult.SUCCESS
        return super().export(spans)


class _RecordingLogExporter(InMemoryLogRecordExporter):
    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.recording = False

    def export(self, batch: Sequence[ReadableLogRecord]) -> LogRecordExportResult:
        if not self.recording:
            return LogRecordExportResult.SUCCESS
        return super().export(batch)


@dataclass
class TestTelemetry:
    __test__ = False  # not a pytest class

    telemetry: Telemetry
    exporter: _RecordingExporter
    log_exporter: _RecordingLogExporter

    @contextmanager
    def record(self) -> Iterator["TestTelemetry"]:
        """Keep the spans and logs emitted inside the block (flushing first to drop earlier)."""
        self.flush()
        self.exporter.clear()
        self.log_exporter.clear()
        self.exporter.recording = self.log_exporter.recording = True
        try:
            yield self
        finally:
            self.flush()
            self.exporter.recording = self.log_exporter.recording = False

    def flush(self) -> None:
        if self.telemetry.tracer_provider is not None:
            self.telemetry.tracer_provider.force_flush()
        if self.telemetry.logger_provider is not None:
            self.telemetry.logger_provider.force_flush()

    def spans(self) -> list[ReadableSpan]:
        self.flush()
        return list(self.exporter.get_finished_spans())

    def logs(self) -> list[ReadableLogRecord]:
        self.flush()
        return list(self.log_exporter.get_finished_logs())


@cache
def install() -> TestTelemetry:
    exporter, log_exporter = _RecordingExporter(), _RecordingLogExporter()
    telemetry = configure_telemetry(
        Settings(_env_file=None, otel_service_name="fleetuw-test", env="test"),
        span_exporter=exporter,
        log_exporter=log_exporter,
        set_global=True,
    )
    return TestTelemetry(telemetry, exporter, log_exporter)
