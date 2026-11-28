"""Local diagnostic JSONL writer; bounded queue, disk I/O only in a daemon thread."""

from collections import deque
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

QUEUE_BYTES = 262144
RECORD_BYTES = 2048
FILE_BYTES = 4 * 1024 * 1024
BACKUPS = 3
_WRITERS = {}


class DiagnosticLog:
    """One writer per bridge/path; an obstructed writer is never replaced by more threads."""

    def __init__(self, path, mode, *, clock=monotonic, all_seconds=1800):
        self.path = Path(path)
        self.mode = mode
        self.clock = clock
        self.until = clock() + all_seconds if mode == "all" else None
        self.queue = deque()
        self.bytes = 0
        self.dropped = 0
        self.reported_dropped = 0
        self.written = 0
        self.error = None
        self.stopping = False
        self.condition = Condition()
        self.thread = None

    @classmethod
    def start(cls, path, mode):
        key = str(path)
        previous = _WRITERS.get(key)
        if previous and previous.thread and previous.thread.is_alive():
            if not previous.stopping:
                previous.mode = mode
                previous.until = previous.clock() + 1800 if mode == "all" else None
            return previous
        writer = cls(path, mode)
        _WRITERS[key] = writer
        writer.thread = Thread(target=writer._run, name="fhem-bridge-diagnostics", daemon=True)
        try:
            writer.thread.start()
        except RuntimeError as err:
            writer.error = str(err)
        return writer

    def offer(self, kind, *, slow=False, **fields):
        if self.mode == "off":
            return
        if self.mode == "all" and self.clock() >= self.until:
            self.mode, self.until = "slow", None
        if self.mode != "all" and not slow:
            return
        if self.stopping or self.error:
            self.dropped += 1
            return
        # Callers provide fixed metadata only, never arguments, tokens or payloads.
        raw = (json.dumps({"time": datetime.now(UTC).isoformat(), "side": "ha", "kind": kind, **fields},
                          separators=(",", ":"), ensure_ascii=True) + "\n").encode()
        if len(raw) > RECORD_BYTES:
            self.dropped += 1
            return
        with self.condition:
            if self.bytes + len(raw) > QUEUE_BYTES:
                self.dropped += 1
                return
            self.queue.append(raw)
            self.bytes += len(raw)
            self.condition.notify()

    def status(self):
        return {"mode": self.mode, "path": str(self.path), "queued_bytes": self.bytes,
                "dropped_records": self.dropped, "written_records": self.written,
                "error": self.error, "stopping": self.stopping}

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        # Never wait for filesystem I/O on the HA event loop.

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        return os.fdopen(os.open(self.path, flags, 0o600), "ab", buffering=16384)

    def _run(self):
        stream = None
        try:
            stream = self._open()
            size = os.fstat(stream.fileno()).st_size
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.queue or self.stopping or self.dropped > self.reported_dropped)
                    gap = None
                    if self.dropped > self.reported_dropped:
                        gap = (json.dumps({"time": datetime.now(UTC).isoformat(), "side": "ha", "kind": "diagnostic_gap",
                                           "lost_records": self.dropped - self.reported_dropped,
                                           "total_dropped": self.dropped}, separators=(",", ":")) + "\n").encode()
                        self.reported_dropped = self.dropped
                    if not self.queue and gap is None:
                        return
                    # A bounded batch keeps the queue lock short even under load.
                    batch = [gap] if gap is not None else []
                    while self.queue and len(batch) < 32:
                        raw = self.queue.popleft()
                        self.bytes -= len(raw)
                        batch.append(raw)
                for raw in batch:
                    if size + len(raw) > FILE_BYTES:
                        stream.close()
                        for number in range(BACKUPS, 0, -1):
                            old = self.path if number == 1 else Path(str(self.path) + f".{number - 1}")
                            if old.exists():
                                os.replace(old, str(self.path) + f".{number}")
                        stream = self._open()
                        size = os.fstat(stream.fileno()).st_size
                    stream.write(raw)
                    size += len(raw)
                stream.flush()
                self.written += len(batch)
        except (OSError, ValueError) as err:
            self.error = f"{type(err).__name__}: {err}"
            with self.condition:
                self.dropped += len(self.queue) + (len(batch) if 'batch' in locals() else 0)
                self.queue.clear()
                self.bytes = 0
        finally:
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
            if _WRITERS.get(str(self.path)) is self:
                _WRITERS.pop(str(self.path), None)
