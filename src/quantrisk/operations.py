"""Thread-safe process counters for local service operations."""

from threading import Lock


class ServiceMetrics:
    def __init__(self) -> None:
        self._lock = Lock()
        self._counters = {
            "imported_batches": 0,
            "imported_records": 0,
            "duplicate_batches": 0,
            "import_failures": 0,
            "risk_calculations": 0,
            "risk_failures": 0,
            "last_calculation_ms": None,
        }

    def imported(self, records: int, inserted: bool) -> None:
        with self._lock:
            if inserted:
                self._counters["imported_batches"] += 1
                self._counters["imported_records"] += records
            else:
                self._counters["duplicate_batches"] += 1

    def calculated(self, elapsed_ms: float) -> None:
        with self._lock:
            self._counters["risk_calculations"] += 1
            self._counters["last_calculation_ms"] = elapsed_ms

    def failed(self, name: str) -> None:
        with self._lock:
            self._counters[name] += 1

    def snapshot(self) -> dict:
        with self._lock:
            return self._counters.copy()
