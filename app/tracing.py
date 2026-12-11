import json
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)

from app import db


class SQLiteSpanExporter(SpanExporter):
    def export(self, spans):
        conn = db.connect()
        for s in spans:
            a = dict(s.attributes or {})
            conn.execute(
                "INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    format(s.context.span_id, "016x"),
                    format(s.context.trace_id, "032x"),
                    format(s.parent.span_id, "016x") if s.parent else None,
                    s.name, a.get("loan_file_id"), a.get("run_id"),
                    s.start_time, s.end_time, s.status.status_code.name, json.dumps(a),
                ),
            )
        conn.close()
        return SpanExportResult.SUCCESS


provider = TracerProvider(resource=Resource.create({"service.name": "reindeer-loan-intake"}))
provider.add_span_processor(SimpleSpanProcessor(SQLiteSpanExporter()))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("reindeer.harness")


def _attr(v):
    return v if isinstance(v, (str, bool, int, float)) else json.dumps(v)


@contextmanager
def span(name, **attrs):
    with tracer.start_as_current_span(name) as s:
        for k, v in attrs.items():
            if v is not None:
                s.set_attribute(k, _attr(v))
        yield lambda **more: [s.set_attribute(k, _attr(v)) for k, v in more.items() if v is not None]
