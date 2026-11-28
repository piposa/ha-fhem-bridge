"""Constant-size statistics since diagnosis began; no measurement history in RAM."""

from datetime import UTC, datetime
from time import monotonic


class Performance:
    """At most 48 aggregates, irrespective of uptime or number of devices."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.metrics = {}
        self.started = clock()
        self.started_at = datetime.now(UTC).isoformat()
        self.last_slow = None

    def add(self, key, value):
        if key not in self.metrics and len(self.metrics) >= 48:
            return
        item = self.metrics.get(key)
        if item is None:
            item = self.metrics[key] = {"count": 0, "total": 0, "minimum": value,
                                       "maximum": value, "latest": value, "maximum_at": None, "slow_count": 0}
        item["count"] += 1
        item["total"] += value
        item["minimum"] = min(item["minimum"], value)
        if item["maximum_at"] is None or value > item["maximum"]:
            item["maximum"] = value
            item["maximum_at"] = datetime.now(UTC).isoformat()
        item["latest"] = value
        threshold = (100 if "loop_delay" in key or "write_wait" in key else
                     50 if key == "fhem_processing_ms" else 250) if key.endswith("_ms") else None
        if threshold is not None and value >= threshold:
            item["slow_count"] += 1
            self.last_slow = {"time": datetime.now(UTC).isoformat(), "metric": key, "duration_ms": value}

    def latest(self, key):
        value = self.metrics.get(key, {}).get("latest")
        return round(value, 3) if value is not None else None

    def snapshot(self):
        durations = {
            key: {**item, **{name: round(item[name], 3) for name in ("total", "minimum", "maximum", "latest")},
                  "average": round(item["total"] / item["count"], 3), "unit": "ms"}
            for key, item in self.metrics.items() if key.endswith("_ms")
        }
        return {"started_at": self.started_at, "last_slow": self.last_slow,
                "sample_seconds": round(self.clock() - self.started, 1), "metrics": durations,
                "counters": {key: round(item["total"], 3) for key, item in self.metrics.items()
                             if not key.endswith("_ms")}}
