import logging

import pytest
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fleetuw.observability.logs import TraceContextFilter
from fleetuw.observability.setup import configure_telemetry
from fleetuw.observability.testing import install
from fleetuw.observability.tracing import span
from tests.support.factories import make_settings, present


def test_settings_read_the_compose_otel_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4317")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "api")
    s = make_settings()
    assert s.otel_exporter_otlp_endpoint == "http://otel-collector:4317"
    assert s.otel_service_name == "api"


def test_telemetry_is_a_no_op_without_an_endpoint() -> None:
    t = configure_telemetry(make_settings())
    assert not t.enabled
    assert t.tracer_provider is None
    assert t.logger_provider is None
    t.shutdown()  # safe when disabled


def test_enabled_telemetry_labels_spans_with_the_service() -> None:
    spans = InMemorySpanExporter()
    t = configure_telemetry(
        make_settings(otel_service_name="api", env="test"),
        span_exporter=spans,
        log_exporter=InMemoryLogRecordExporter(),  # type: ignore[no-untyped-call]
        set_global=False,
    )
    assert t.enabled

    with present(t.tracer_provider).get_tracer("t").start_as_current_span("unit"):
        pass
    t.shutdown()

    (finished,) = spans.get_finished_spans()
    labels = finished.resource.attributes
    assert (labels["service.name"], labels["deployment.environment"]) == ("api", "test")


def test_fleetuw_logs_are_exported_with_the_trace_context() -> None:
    otel = install()
    log = logging.getLogger("fleetuw.test")
    log.setLevel(logging.INFO)
    with otel.record():
        log.info("outside any span")
        with span("unit") as s:
            log.info("inside %s", "a span")
    by_body = {str(r.log_record.body): r.log_record for r in otel.logs()}
    inside = by_body["inside a span"]
    assert inside.trace_id == s.get_span_context().trace_id
    assert inside.span_id == s.get_span_context().span_id
    assert by_body["outside any span"].trace_id == 0


def test_stderr_records_carry_the_trace_context() -> None:
    otel = install()
    tracer = present(otel.telemetry.tracer_provider).get_tracer("t")
    f = TraceContextFilter()
    outside = logging.LogRecord("fleetuw", logging.INFO, __file__, 1, "x", None, None)
    assert f.filter(outside)
    assert outside.__dict__["trace_id"] == "-"
    with tracer.start_as_current_span("s") as s:
        inside = logging.LogRecord("fleetuw", logging.INFO, __file__, 1, "x", None, None)
        f.filter(inside)
    assert inside.__dict__["trace_id"] == format(s.get_span_context().trace_id, "032x")
    assert inside.__dict__["span_id"] == format(s.get_span_context().span_id, "016x")
