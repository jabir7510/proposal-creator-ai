"""Tiny in-process, thread-safe metrics registry rendered as Prometheus text (no dependencies).

Labels are bounded: method, route template (never the raw path) and status class.
"""

import threading
from collections import defaultdict

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class HttpMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count: dict[tuple[str, str, str], int] = defaultdict(int)
        self._buckets: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * len(BUCKETS))
        self._sum: dict[tuple[str, str], float] = defaultdict(float)
        self._total: dict[tuple[str, str], int] = defaultdict(int)

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        method = method if method in _METHODS else "OTHER"
        status_class = f"{status // 100}xx"
        with self._lock:
            self._count[(method, route, status_class)] += 1
            key = (method, route)
            self._total[key] += 1
            self._sum[key] += seconds
            row = self._buckets[key]
            for i, bound in enumerate(BUCKETS):
                if seconds <= bound:
                    row[i] += 1

    def render(self) -> list[str]:
        with self._lock:
            counts = dict(self._count)
            buckets = {k: list(v) for k, v in self._buckets.items()}
            sums, totals = dict(self._sum), dict(self._total)
        lines = [
            "# HELP http_requests_total HTTP requests by method, route template and status class.",
            "# TYPE http_requests_total counter",
        ]
        for (m, r, c), n in sorted(counts.items()):
            lines.append(
                f'http_requests_total{{method="{m}",route="{escape(r)}",status_class="{c}"}} {n}'
            )
        lines += [
            "# HELP http_request_duration_seconds HTTP request latency.",
            "# TYPE http_request_duration_seconds histogram",
        ]
        for (m, r), row in sorted(buckets.items()):
            base = f'method="{m}",route="{escape(r)}"'
            for bound, n in zip(BUCKETS, row, strict=True):
                lines.append(f'http_request_duration_seconds_bucket{{{base},le="{bound}"}} {n}')
            total = totals[(m, r)]
            lines.append(f'http_request_duration_seconds_bucket{{{base},le="+Inf"}} {total}')
            lines.append(f"http_request_duration_seconds_sum{{{base}}} {sums[(m, r)]:.6f}")
            lines.append(f"http_request_duration_seconds_count{{{base}}} {total}")
        return lines


http_metrics = HttpMetrics()
