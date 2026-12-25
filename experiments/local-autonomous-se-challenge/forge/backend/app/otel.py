"""OpenTelemetry setup: FastAPI auto-instrumentation + manual spans for the DAG."""

from __future__ import annotations

import logging

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

log = logging.getLogger(__name__)

_provider: TracerProvider | None = None


def setup_tracing(settings, app=None) -> None:
    global _provider
    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)

    if settings.otel_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_endpoint))
            )
            log.info("OTLP trace export enabled -> %s", settings.otel_endpoint)
        except Exception as exc:  # exporter import/config failure must not kill the app
            log.warning("OTLP exporter unavailable (%s); spans stay local", exc)
    else:
        log.info("no OTEL endpoint configured; spans recorded locally only")

    trace.set_tracer_provider(provider)
    _provider = provider

    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor().instrument_app(
            app, excluded_urls="healthz,readyz,/ws,/metrics"
        )


def shutdown_tracing() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None


def get_tracer(name: str = "forge") -> trace.Tracer:
    return trace.get_tracer(name)