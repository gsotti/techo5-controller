"""The devices' logs, as their ESPHome API link sends them (echod internal/feature/api/logs.go).

Each device's lines are kept in memory only, the newest MAX_LINES of them, so the dashboard can show
what a device said shortly before it went offline, and follow it live while it is online. Nothing is
written to disk or to the controller's own log: a device's log can name rooms and devices and, at some
levels, what was said to it.

DEVICE_LOG_LEVEL picks how much the devices send: error, warn, info (the default), debug or off (no
subscription at all). A device sends a subscriber the lines it kept from before first, then each as it
comes; Home Assistant, if it takes the log too, gets the live lines as well.
"""
from __future__ import annotations

import itertools
import os
import re
import threading
import time
from collections import deque

from aioesphomeapi.model import LogLevel

MAX_LINES = 2000
MAX_TEXT = 2000                       # characters kept of one line
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

LEVEL_NAMES = {
    LogLevel.LOG_LEVEL_ERROR: "error", LogLevel.LOG_LEVEL_WARN: "warn", LogLevel.LOG_LEVEL_INFO: "info",
    LogLevel.LOG_LEVEL_CONFIG: "config", LogLevel.LOG_LEVEL_DEBUG: "debug",
    LogLevel.LOG_LEVEL_VERBOSE: "verbose", LogLevel.LOG_LEVEL_VERY_VERBOSE: "verbose",
}
_FROM_ENV = {"error": LogLevel.LOG_LEVEL_ERROR, "warn": LogLevel.LOG_LEVEL_WARN, "warning": LogLevel.LOG_LEVEL_WARN,
             "info": LogLevel.LOG_LEVEL_INFO, "debug": LogLevel.LOG_LEVEL_DEBUG}


def level_from_env(env=os.environ) -> LogLevel | None:
    """DEVICE_LOG_LEVEL as the level to subscribe at; None for off. Unknown values mean info."""
    v = (env.get("DEVICE_LOG_LEVEL") or "info").strip().lower()
    if v in ("off", "none", "0", "false"):
        return None
    return _FROM_ENV.get(v, LogLevel.LOG_LEVEL_INFO)


def clean(message) -> str:
    text = message.decode("utf-8", "replace") if isinstance(message, (bytes, bytearray)) else str(message)
    text = _ANSI.sub("", text).replace("\r", "").rstrip("\n")
    return text[:MAX_TEXT]


class DeviceLogs:
    """Per device, the newest MAX_LINES lines: {seq, at, level, text}. seq grows across all devices, so
    a reader asks for what came after the last one it has."""

    def __init__(self, max_lines: int = MAX_LINES):
        self.max_lines = max_lines
        self._lines: dict[str, deque] = {}
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    def _put(self, device_id: str, level: str, text: str) -> None:
        with self._lock:
            q = self._lines.get(device_id)
            if q is None:
                q = self._lines[device_id] = deque(maxlen=self.max_lines)
            q.append({"seq": next(self._seq), "at": time.time(), "level": level, "text": text})

    def add(self, device_id: str, level: int, message) -> None:
        text = clean(message)
        if text:
            self._put(device_id, LEVEL_NAMES.get(level, "info"), text)

    def mark(self, device_id: str, text: str) -> None:
        """A line of the controller's own: connected, connection lost."""
        self._put(device_id, "controller", text)

    def get(self, device_id: str, after: int = 0, limit: int = 500) -> list[dict]:
        with self._lock:
            lines = [dict(l) for l in self._lines.get(device_id, ()) if l["seq"] > after]
        return lines[-limit:] if limit else lines

    def drop(self, device_id: str) -> None:
        with self._lock:
            self._lines.pop(device_id, None)

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            if old in self._lines:
                self._lines[new] = self._lines.pop(old)
