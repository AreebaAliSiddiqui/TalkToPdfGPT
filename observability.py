"""Optional Sentry / OpenTelemetry initialization and Prometheus /metrics exporter."""

import logging
import os
import threading

logger = logging.getLogger(__name__)

_DEFAULT_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def _escape_label_value(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class MetricsRegistry:
    """Thread-safe in-process registry exporting Prometheus text format."""

    def __init__(self, buckets: tuple[float, ...] = _DEFAULT_BUCKETS):
        self._lock = threading.Lock()
        self._buckets = tuple(sorted(buckets))
        self._request_counts: dict[tuple[str, str, str], int] = {}
        self._latency_buckets: dict[tuple[str, str], list[int]] = {}
        self._latency_sums: dict[tuple[str, str], float] = {}
        self._latency_counts: dict[tuple[str, str], int] = {}
        self._gemini_tokens: dict[str, int] = {}

    def record_request(self, method: str, path: str, status_code: int, duration_seconds: float) -> None:
        method_key = (method or "GET").upper()
        path_key = path or "other"
        status_key = str(status_code)
        dur = max(0.0, float(duration_seconds))

        with self._lock:
            counter_key = (method_key, path_key, status_key)
            self._request_counts[counter_key] = self._request_counts.get(counter_key, 0) + 1

            hist_key = (method_key, path_key)
            if hist_key not in self._latency_buckets:
                self._latency_buckets[hist_key] = [0] * len(self._buckets)
                self._latency_sums[hist_key] = 0.0
                self._latency_counts[hist_key] = 0

            bucket_counts = self._latency_buckets[hist_key]
            for idx, bound in enumerate(self._buckets):
                if dur <= bound:
                    bucket_counts[idx] += 1
            self._latency_sums[hist_key] += dur
            self._latency_counts[hist_key] += 1

    def record_gemini_tokens(self, usage: dict) -> None:
        if not isinstance(usage, dict):
            return
        with self._lock:
            for field, label in (
                ("prompt_tokens", "prompt"),
                ("output_tokens", "output"),
                ("total_tokens", "total"),
            ):
                try:
                    val = int(usage.get(field) or 0)
                except (TypeError, ValueError):
                    val = 0
                if val > 0:
                    self._gemini_tokens[label] = self._gemini_tokens.get(label, 0) + val

    def reset(self) -> None:
        with self._lock:
            self._request_counts.clear()
            self._latency_buckets.clear()
            self._latency_sums.clear()
            self._latency_counts.clear()
            self._gemini_tokens.clear()

    def render_prometheus(self) -> str:
        lines: list[str] = [
            "# HELP http_requests_total Total number of HTTP requests handled.",
            "# TYPE http_requests_total counter",
        ]
        with self._lock:
            for (method, path, status), count in sorted(self._request_counts.items()):
                m = _escape_label_value(method)
                p = _escape_label_value(path)
                s = _escape_label_value(status)
                lines.append(f'http_requests_total{{method="{m}",path="{p}",status="{s}"}} {count}')

            lines.extend([
                "# HELP http_request_duration_seconds HTTP request latency in seconds.",
                "# TYPE http_request_duration_seconds histogram",
            ])
            for (method, path) in sorted(self._latency_counts.keys()):
                m = _escape_label_value(method)
                p = _escape_label_value(path)
                bucket_counts = self._latency_buckets[(method, path)]
                for bound, count in zip(self._buckets, bucket_counts):
                    lines.append(
                        f'http_request_duration_seconds_bucket{{method="{m}",path="{p}",le="{bound}"}} {count}'
                    )
                total_count = self._latency_counts[(method, path)]
                total_sum = self._latency_sums[(method, path)]
                lines.append(
                    f'http_request_duration_seconds_bucket{{method="{m}",path="{p}",le="+Inf"}} {total_count}'
                )
                lines.append(f'http_request_duration_seconds_sum{{method="{m}",path="{p}"}} {total_sum:.6f}')
                lines.append(f'http_request_duration_seconds_count{{method="{m}",path="{p}"}} {total_count}')

            lines.extend([
                "# HELP gemini_tokens_total Total Gemini tokens consumed.",
                "# TYPE gemini_tokens_total counter",
            ])
            for token_type, count in sorted(self._gemini_tokens.items()):
                t = _escape_label_value(token_type)
                lines.append(f'gemini_tokens_total{{type="{t}"}} {count}')

        return "\n".join(lines) + "\n"


def init_sentry(dsn: str | None = None, environment: str | None = None, traces_sample_rate: float | None = None) -> bool:
    """Initialize Sentry error tracking when SENTRY_DSN is configured."""
    resolved_dsn = (os.getenv("SENTRY_DSN", "") if dsn is None else dsn).strip()
    if not resolved_dsn:
        return False

    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed; skipping Sentry initialization.")
        return False

    env = (os.getenv("SENTRY_ENVIRONMENT", "") if environment is None else environment).strip() or None
    if traces_sample_rate is None:
        raw_rate = os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.0").strip() or "0.0"
        try:
            rate = float(raw_rate)
        except ValueError:
            rate = 0.0
    else:
        rate = float(traces_sample_rate)

    try:
        sentry_sdk.init(
            dsn=resolved_dsn,
            integrations=[FlaskIntegration()],
            environment=env,
            traces_sample_rate=max(0.0, min(1.0, rate)),
            send_default_pii=False,
        )
    except Exception:
        logger.warning("Failed to initialize Sentry; continuing without Sentry monitoring.", exc_info=True)
        return False
    logger.info("Sentry monitoring initialized (environment=%s)", env or "default")
    return True


def init_otel(app, endpoint: str | None = None, service_name: str | None = None) -> bool:
    """Initialize OpenTelemetry OTLP tracing when OTEL_EXPORTER_OTLP_ENDPOINT is configured."""
    resolved_endpoint = (os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "") if endpoint is None else endpoint).strip()
    if not resolved_endpoint:
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.flask import FlaskInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning(
            "OTEL_EXPORTER_OTLP_ENDPOINT is set but OpenTelemetry packages are not installed; skipping OTel initialization."
        )
        return False

    svc = (os.getenv("OTEL_SERVICE_NAME", "talktopdf") if service_name is None else service_name).strip() or "talktopdf"
    try:
        provider = TracerProvider(resource=Resource.create({"service.name": svc}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=resolved_endpoint)))
        trace.set_tracer_provider(provider)
        FlaskInstrumentor().instrument_app(app)
    except Exception:
        logger.warning("Failed to initialize OpenTelemetry; continuing without tracing.", exc_info=True)
        return False
    logger.info("OpenTelemetry tracing initialized (service=%s)", svc)
    return True
