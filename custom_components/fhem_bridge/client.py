"""Asynchronous JSON Lines transport for HABridge."""

import asyncio
from collections import Counter
from hashlib import sha256
from hmac import compare_digest
import json
import logging
import ssl

from .performance import Performance

FRAME_LIMIT = 65536
TIMEOUT = 8
_LOGGER = logging.getLogger(__name__)


class BridgeError(Exception):
    """The bridge rejected a request or became unreachable."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.detail = detail


def _tls_context():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _fingerprint(writer):
    ssl_object = writer.get_extra_info("ssl_object")
    certificate = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    if not certificate:
        raise BridgeError("missing_certificate")
    return sha256(certificate).hexdigest()


async def probe_fingerprint(host, port):
    """Fetch the presented certificate without sending credentials."""
    async with asyncio.timeout(TIMEOUT):
        _, writer = await asyncio.open_connection(host, port, ssl=_tls_context())
    try:
        return _fingerprint(writer)
    finally:
        writer.close()
        try:
            async with asyncio.timeout(2):
                await writer.wait_closed()
        except (OSError, TimeoutError):
            writer.transport.abort()
        except BaseException:
            writer.transport.abort()
            raise


class BridgeClient:
    """A single TLS connection with correlated requests and push frames."""

    def __init__(self, host, port, token, fingerprint, push=None, *, diagnostics=False):
        self.host = host
        self.port = port
        self.token = token
        self.fingerprint = fingerprint
        self.push = push
        self.writer = None
        self.reader_task = None
        self.read_error = None
        self.pending = {}
        self.serial = 0
        self.epoch = None
        self.session_id = None
        self.heartbeat = None
        self.monitor_task = None
        self.last_request = 0
        self.frames = Counter()
        self.bytes = Counter()
        self.capabilities = frozenset()
        self.performance = Performance() if diagnostics else None
        self.remote_performance = {}
        self.last_latency_ping = 0
        self.diagnostic_listener = None
        self.diagnostic_log = None

    async def connect(self):
        """Verify TLS and negotiate the server protocol."""
        self.read_error = None
        try:
            async with asyncio.timeout(TIMEOUT):
                reader, self.writer = await asyncio.open_connection(
                    self.host, self.port, ssl=_tls_context(), limit=FRAME_LIMIT
                )
                if not compare_digest(_fingerprint(self.writer), self.fingerprint):
                    raise BridgeError("certificate_changed")
                self.reader_task = asyncio.create_task(self._read(reader, self.writer))
                hello = await self.request("hello", token=self.token, version=1, features=["reading_batches", *(["performance_diagnostics"] if self.performance else [])])
            required = {"subscribe_append", "ha_selection", "attributes", "set_attribute"}
            if hello.get("version") != 1 or not required.issubset(hello.get("capabilities", [])):
                raise BridgeError("incompatible_protocol")
            if not isinstance(hello.get("server_id"), str) or not hello["server_id"]:
                raise BridgeError("invalid_server_identity")
            self.capabilities = frozenset(hello["capabilities"])
            self.epoch = hello.get("epoch")
            self.session_id = hello.get("session_id", self.epoch)
            return hello["server_id"]
        except BaseException:
            await self.close()
            raise

    async def close(self):
        """Close the transport and fail outstanding calls."""
        monitor, self.monitor_task = self.monitor_task, None
        if monitor is not None:
            monitor.cancel()
            await asyncio.wait({monitor})
            if not monitor.cancelled():
                monitor.exception()
        heartbeat, self.heartbeat = self.heartbeat, None
        if heartbeat is not None:
            heartbeat.cancel()
        writer, self.writer = self.writer, None
        reader_task, self.reader_task = self.reader_task, None
        if writer is not None:
            writer.close()
        for future in self.pending.values():
            if not future.done():
                future.set_exception(BridgeError("connection_closed"))
        if reader_task is not None and not reader_task.done():
            reader_task.cancel()
            # Wait for the reader without consuming cancellation of the caller.
            await asyncio.wait({reader_task})
            if not reader_task.cancelled():
                reader_task.result()
        if writer is not None:
            try:
                async with asyncio.timeout(2):
                    await writer.wait_closed()
            except TimeoutError:
                writer.transport.abort()
            except OSError:
                pass

    async def monitor(self):
        while self.writer is not None and not self.writer.is_closing():
            expected = asyncio.get_running_loop().time() + 1
            await asyncio.sleep(1)
            delay = max(0, asyncio.get_running_loop().time() - expected) * 1000
            self.performance.add("ha_loop_delay_ms", delay)
            if self.diagnostic_log:
                self.diagnostic_log.offer("ha_loop_delay", slow=delay >= 100, duration_ms=round(delay, 3),
                                      session=self.session_id)

    async def keepalive(self):
        """Keep the writer responsive while independent synchronization awaits data."""
        try:
            while self.writer is not None and not self.writer.is_closing():
                await asyncio.sleep(15)
                now = asyncio.get_running_loop().time()
                if now - self.last_request >= 15 or (self.performance and now - self.last_latency_ping >= 30):
                    self.last_latency_ping = now
                    fields = {}
                    if self.performance:
                        metrics = self.performance.snapshot()["metrics"]
                        fields["ha_started_at"] = self.performance.started_at
                        fields["ha_latency"] = {key: value for key, value in metrics.items() if key in {
                            "ping_rtt_ms", "request_rtt_ms", "transport_wait_ms", "ha_loop_delay_ms", "ha_write_wait_ms"}}
                    await self.request("ping", **fields)
                if self.performance and self.diagnostic_listener:
                    self.diagnostic_listener()
        except (OSError, TimeoutError, BridgeError) as err:
            self.read_error = err
            if self.writer is not None:
                self.writer.close()

    async def request(self, operation, **fields):
        """Send one request and wait for its correlated reply."""
        if self.writer is None or self.writer.is_closing():
            raise BridgeError("connection_closed")
        self.serial += 1
        request_id = str(self.serial)
        payload = json.dumps({"op": operation, "id": request_id, **fields}).encode() + b"\n"
        if len(payload) > FRAME_LIMIT:
            raise BridgeError("frame_too_large")
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        started = asyncio.get_running_loop().time()
        write_wait_ms = None
        try:
            async with asyncio.timeout(TIMEOUT):
                self.last_request = asyncio.get_running_loop().time()
                self.writer.write(payload)
                if self.performance:
                    self.performance.add("tx_frames", 1)
                    self.performance.add("tx_bytes", len(payload))
                self.frames["tx:" + operation] += 1
                self.bytes["tx:" + operation] += len(payload)
                await self.writer.drain()
                if self.performance:
                    write_wait_ms = round((asyncio.get_running_loop().time() - started) * 1000, 3)
                    self.performance.add("ha_write_wait_ms", write_wait_ms)
                reply = await future
        except TimeoutError:
            if self.performance:
                self.performance.add("timeouts", 1)
            if self.diagnostic_log:
                self.diagnostic_log.offer("timeout", slow=True, session=self.session_id, request=request_id,
                                          operation=operation, device=fields.get("device"),
                                          duration_ms=round((asyncio.get_running_loop().time() - started) * 1000, 3), write_wait_ms=write_wait_ms)
            _LOGGER.warning("Bridge %s:%s request timed out op=%s id=%s device=%s elapsed_ms=%.0f pending=%d",
                            self.host, self.port, operation, request_id, fields.get("device", "-"),
                            (asyncio.get_running_loop().time() - started) * 1000, len(self.pending))
            _LOGGER.debug("Bridge request timeout traceback", exc_info=True)
            raise
        finally:
            self.pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()
        if self.performance:
            elapsed_ms = (asyncio.get_running_loop().time() - started) * 1000
            self.performance.add("request_rtt_ms", elapsed_ms)
            # The operation set is protocol-defined; never use device names as metric keys.
            if operation in {"ping", "describe", "subscribe", "subscribe_more", "list", "execute", "invoke", "attributes", "edit_attribute"}:
                self.performance.add(operation + "_rtt_ms", elapsed_ms)
            timing = reply.get("_timing_ms")
            if isinstance(timing, (int, float)) and 0 <= timing <= elapsed_ms:
                self.performance.add("fhem_processing_ms", timing)
                self.performance.add("transport_wait_ms", elapsed_ms - timing)
            if operation == "ping":
                self.remote_performance = reply.get("_performance", {"enabled": False})
        if self.diagnostic_log:
            elapsed_ms = (asyncio.get_running_loop().time() - started) * 1000
            self.diagnostic_log.offer("request", slow=elapsed_ms >= 250 or not reply.get("ok"), session=reply.get("session_id", self.session_id),
                                      request=request_id, operation=operation, device=fields.get("device"),
                                      duration_ms=round(elapsed_ms, 3), write_wait_ms=write_wait_ms, fhem_ms=reply.get("_timing_ms"),
                                      ok=bool(reply.get("ok")))
        if not reply.get("ok"):
            error = reply.get("error", {})
            raise BridgeError(error.get("code", "fhem_error"), error.get("message"))
        return reply

    async def _read(self, reader, writer):
        try:
            while line := await reader.readline():
                if len(line) > FRAME_LIMIT or not line.endswith(b"\n"):
                    raise BridgeError("invalid_frame")
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    raise BridgeError("invalid_frame")
                kind = "reply" if "id" in frame else frame.get("type")
                if not isinstance(kind, str) or kind not in {
                        "reply", "reading", "readings", "event", "snapshot", "snapshot_end", "catalog_changed",
                        "config_status", "log", "reading_gap"}:
                    kind = "unknown"
                if self.performance:
                    self.performance.add("rx_frames", 1)
                    self.performance.add("rx_bytes", len(line))
                self.frames["rx:" + kind] += 1
                self.bytes["rx:" + kind] += len(line)
                if "id" in frame:
                    future = self.pending.get(frame["id"])
                    if future is not None and not future.done():
                        future.set_result(frame)
                elif self.push is not None:
                    self.push(frame)
        except (OSError, ValueError, TypeError, KeyError, BridgeError) as err:
            if isinstance(err, (BridgeError, OSError)):
                self.read_error = err
            else:
                self.read_error = BridgeError("invalid_frame")
        finally:
            writer.close()
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(self.read_error or BridgeError("connection_closed"))

    async def descriptions(self, devices, writable=(), *, cached=None, failures=None):
        """Pace FHEM calls that enumerate commands on its main loop."""
        profiles = {}
        writable = set(writable)
        self.profile_cache_statistics = {"checked": 0, "reused": 0, "fresh": 0, "batches": 0}

        def fields(device):
            previous = cached.get(device) if cached and "profile_cache" in self.capabilities else None
            validators = {}
            if previous and {"revision", "reading_schema", "device_instance"} <= previous.keys():
                validators = {"if_revision": previous["revision"], "reading_schema": previous["reading_schema"],
                              "device_instance": previous["device_instance"]}
            return {"device": device, "commands": device in writable, **validators}

        async def responses():
            if "describe_many" not in self.capabilities:
                for device in devices:
                    yield device, None
                return
            devices_list = list(devices)
            for offset in range(0, len(devices_list), 16):
                remaining = devices_list[offset:offset + 16]
                while remaining:
                    reply = await self.request("describe_many", items=[fields(device) for device in remaining])
                    self.profile_cache_statistics["batches"] += 1
                    next_offset = reply.get("next_offset")
                    count = len(remaining) if next_offset is None else next_offset
                    if not isinstance(count, int) or not 1 <= count <= len(remaining):
                        raise BridgeError("bad_request", "Invalid profile batch continuation")
                    items = reply.get("items", [])
                    if len(items) != count or [item.get("device") for item in items] != remaining[:count]:
                        raise BridgeError("bad_request", "Invalid profile batch response")
                    for device, item in zip(remaining[:count], items, strict=True):
                        yield device, item
                    remaining = remaining[count:]

        async for device, response in responses():
            commands = device in writable
            previous = cached.get(device) if cached and "profile_cache" in self.capabilities else None
            try:
                profile = response if response is not None else await self.request("describe", **fields(device))
                if profile.get("error"):
                    raise BridgeError(profile["error"])
                self.profile_cache_statistics["checked"] += 1
                if profile.get("unchanged") and previous:
                    profiles[device] = previous
                    self.profile_cache_statistics["reused"] += 1
                    continue
                if profile.get("unchanged"):
                    raise BridgeError("bad_request", "Unchanged profile without a valid local cache")
                self.profile_cache_statistics["fresh"] += 1
                model_reading = {"CUL_WS": "DEVTYPE", "ESA2000": "type", "TSESA": "type"}.get(profile.get("type"))
                if (model_reading and not profile["attributes"].get("model") and model_reading in profile["readings"]):
                    await self._read_telegram_model(device, profile, model_reading)
            except (BridgeError, TimeoutError) as err:
                if str(err) == "not_allowed":
                    continue
                if failures is None or (isinstance(err, BridgeError) and str(err) not in {
                        "bad_request", "limit_exceeded", "catalog_changed"}):
                    raise
                failures[device] = str(err) or type(err).__name__
                continue
            profiles[device] = profile
            if commands and "paced_requests" not in self.capabilities:
                await asyncio.sleep(0.01)
        return profiles

    async def _read_telegram_model(self, device, profile, reading):
        """Read the telegram family when the module publishes one."""
        try:
            reply = await self.request("read", device=device, readings=[reading])
        except BridgeError as err:
            if str(err) != "not_allowed":
                raise
            return
        if (items := reply.get("items")) and (value := items[0].get("value")) and value.lower() != "unknown":
            profile["device_model"] = value

    async def catalog(self):
        """Fetch a consistent paginated catalog."""
        for attempt in range(3):
            items = []
            fields = {}
            try:
                while True:
                    reply = await self.request("list", **fields)
                    items.extend(reply["items"])
                    offset = reply["next_offset"]
                    if offset is None:
                        return items
                    fields = {"offset": offset, "revision": reply["revision"]}
            except BridgeError as err:
                if str(err) != "catalog_changed" or attempt == 2:
                    raise
        raise BridgeError("catalog_changed")
