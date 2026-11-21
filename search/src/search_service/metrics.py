"""Per-application Prometheus registry. All dimensions are bounded categories."""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.operations = Counter(
            "search_operations_total",
            "Additional bounded service operations.",
            ("operation", "outcome"),
            registry=self.registry,
        )
        self.operation_duration = Histogram(
            "search_operation_duration_seconds",
            "Additional service operation latency.",
            ("operation", "outcome"),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.http_requests = Counter(
            "search_http_requests_total",
            "Completed HTTP requests.",
            ("method", "route", "status_class"),
            registry=self.registry,
        )
        self.http_duration = Histogram(
            "search_http_request_duration_seconds",
            "HTTP request latency in seconds.",
            ("method", "route", "status_class"),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.http_in_progress = Gauge(
            "search_http_requests_in_progress",
            "HTTP requests currently being handled.",
            registry=self.registry,
        )
        self.queries = Counter(
            "search_queries_total",
            "Search use cases started.",
            ("outcome", "has_filters"),
            registry=self.registry,
        )
        self.query_duration = Histogram(
            "search_query_duration_seconds",
            "Search use case latency in seconds.",
            ("outcome", "has_filters"),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.query_errors = Counter(
            "search_query_errors_total",
            "Search use case failures.",
            ("category",),
            registry=self.registry,
        )
        self.query_results = Histogram(
            "search_query_results",
            "Authorized total results returned by successful queries.",
            buckets=(0, 1, 5, 10, 20, 50, 100, 1000, 10000),
            registry=self.registry,
        )
        self.index_operations = Counter(
            "search_index_operations_total",
            "Complete revision upserts started.",
            ("operation", "outcome"),
            registry=self.registry,
        )
        self.index_duration = Histogram(
            "search_index_duration_seconds",
            "Complete revision upsert latency in seconds.",
            ("operation", "outcome"),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.index_errors = Counter(
            "search_index_errors_total",
            "Complete revision upsert failures.",
            ("category",),
            registry=self.registry,
        )
        self.delete_operations = Counter(
            "search_delete_operations_total",
            "Deletion use cases started.",
            ("outcome",),
            registry=self.registry,
        )
        self.delete_duration = Histogram(
            "search_delete_duration_seconds",
            "Deletion latency in seconds.",
            ("outcome",),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.delete_errors = Counter(
            "search_delete_errors_total",
            "Deletion use case failures.",
            ("category",),
            registry=self.registry,
        )
        self.backend_operations = Counter(
            "search_backend_operations_total",
            "Logical OpenSearch calls, including retries.",
            ("operation", "outcome"),
            registry=self.registry,
        )
        self.backend_duration = Histogram(
            "search_backend_duration_seconds",
            "Logical OpenSearch call latency in seconds.",
            ("operation", "outcome"),
            buckets=BUCKETS,
            registry=self.registry,
        )
        self.backend_errors = Counter(
            "search_backend_errors_total",
            "OpenSearch errors by bounded category.",
            ("operation", "category"),
            registry=self.registry,
        )
        # Set only after an existing readiness check; no polling or extra cluster queries.
        self.backend_available = Gauge(
            "search_backend_available",
            "Last readiness result (1 available, 0 unavailable).",
            registry=self.registry,
        )
        self.backend_available.set(float("nan"))
        self.telemetry_errors = Counter(
            "search_telemetry_errors_total",
            "Instrumentation/export failures.",
            ("component",),
            registry=self.registry,
        )
