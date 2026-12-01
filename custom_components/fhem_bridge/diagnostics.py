"""Diagnostic downloads without tokens, attribute contents or reading values."""

from .device_config import CONF_LOGS, PERMISSIONS, settings
from .const import CONF_DEVICES, DOMAIN


def diagnostics(entry, sources=None):
    current = settings(entry)
    runtime = getattr(entry, "runtime_data", None)
    chosen = set(current.get(CONF_DEVICES, ())) if sources is None else set(sources)
    return {
        "connection": {
            "connected": bool(runtime and runtime.client and runtime.client.writer and not runtime.client.writer.is_closing()),
            "capabilities": sorted(runtime.client.capabilities) if runtime and runtime.client else [],
            "frames": dict(getattr(runtime.client, "frames", {})) if runtime and runtime.client else {},
            "bytes": dict(getattr(runtime.client, "bytes", {})) if runtime and runtime.client else {},
        },
        "performance": performance_snapshot(runtime.client) if runtime and runtime.client else {"enabled": False},
        "profile_cache": getattr(runtime.client, "profile_cache_statistics", {}) if runtime and runtime.client else {},
        "devices": [
            {
                "source": source,
                "type": profile.get("type"),
                "model": profile.get("attributes", {}).get("model") or profile.get("device_model"),
                "group": runtime.device_key(source),
                "readings": list(profile.get("readings", [])),
                "actions": sorted(profile.get("actions", {})),
                "permissions": {key: source in current.get(key, ()) for key in (*PERMISSIONS, CONF_LOGS)},
                "publications": [
                    {"key": key, "mode": item.get("mode")}
                    for key, item in runtime.publications.resolved.get(source, {}).get("choices", {}).items()
                ],
            }
            for source in sorted(chosen)
            if runtime and (profile := runtime.profiles.get(source)) is not None
        ],
    }


async def async_get_config_entry_diagnostics(hass, entry):
    return diagnostics(entry)


async def async_get_device_diagnostics(hass, entry, device):
    runtime = getattr(entry, "runtime_data", None)
    sources = []
    if runtime:
        prefix = f"{entry.unique_id}/"
        for domain, identifier in device.identifiers:
            if domain == DOMAIN and identifier.startswith(prefix):
                key = identifier.removeprefix(prefix)
                sources.extend(runtime.groups.get(key, {}).get("members", [key]))
    return diagnostics(entry, sources)


def performance_snapshot(client):
    performance = getattr(client, "performance", None)
    if performance is None:
        return {"enabled": False}
    snapshot = performance.snapshot()
    span = snapshot["sample_seconds"]
    snapshot["rates_per_second"] = {
        name: round(snapshot["counters"].get(name, 0) / span, 3) if span else 0
        for name in ("rx_bytes", "tx_bytes", "rx_frames", "tx_frames")
    }
    return {"enabled": True, "ha": snapshot, "fhem": client.remote_performance,
            "file_log": client.diagnostic_log.status() if client.diagnostic_log else {"mode": "off"}}
