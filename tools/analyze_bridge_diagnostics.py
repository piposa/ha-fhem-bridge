#!/usr/bin/env python3
"""Summarize HA/FHEM diagnostic JSONL files offline; never contacts a live system."""
import argparse
from collections import Counter
import json


def records(paths, errors):
    for path in paths:
        with open(path, encoding="utf-8") as file:
            for number, line in enumerate(file, 1):
                try:
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        raise ValueError("not an object")
                    yield item
                except (ValueError, TypeError):
                    errors["invalid_lines"] += 1


def analyze(paths):
    errors = Counter()
    groups = {}
    slowest = []
    kinds = Counter()
    losses = Counter()
    traffic_summaries = 0
    for item in records(paths, errors):
        kinds[(item.get("side", "unknown"), item.get("kind", "unknown"))] += 1
        if item.get("kind") == "diagnostic_gap":
            lost = item.get("lost_records", 0)
            if isinstance(lost, int) and lost >= 0:
                losses[item.get("side", "unknown")] += lost
        if item.get("kind") == "traffic_summary":
            traffic_summaries += 1
        duration = item.get("duration_ms")
        if not isinstance(duration, (int, float)):
            continue
        key = (item.get("side"), item.get("kind"), item.get("operation"), item.get("device_name") or item.get("device"))
        group = groups.setdefault(key, {"count": 0, "total_ms": 0, "min_ms": duration, "max_ms": duration})
        group["count"] += 1
        group["total_ms"] += duration
        group["min_ms"] = min(group["min_ms"], duration)
        group["max_ms"] = max(group["max_ms"], duration)
        slowest.append(item)
        slowest.sort(key=lambda row: row["duration_ms"], reverse=True)
        del slowest[20:]
    wanted = {(row.get("session"), row.get("request")) for row in slowest if row.get("request") is not None}
    correlated = []
    for item in records(paths, Counter()):
        if (item.get("session"), item.get("request")) in wanted:
            correlated.append(item)
            if len(correlated) >= 100:
                break
    summaries = [{"side": key[0], "kind": key[1], "operation": key[2], "device": key[3],
                  **value, "average_ms": round(value["total_ms"] / value["count"], 3)}
                 for key, value in groups.items()]
    return {"record_counts": [{"side": side, "kind": kind, "count": count}
                              for (side, kind), count in kinds.items()],
            "invalid_lines": errors["invalid_lines"],
            "recorded_losses": dict(losses), "traffic_summaries": traffic_summaries,
            "loss_note": "Missing loss markers do not prove a complete recording after a crash or write failure.",
            "slowest_groups": sorted(summaries, key=lambda row: row["max_ms"], reverse=True)[:20],
            "slowest_measurements": slowest, "correlated_measurements": correlated}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", help="JSONL files, including rotated files if required")
    args = parser.parse_args()
    print(json.dumps(analyze(args.files), ensure_ascii=False, indent=2))
