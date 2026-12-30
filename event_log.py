# event_log.py
"""Последние события сервера для показа в журнале приложения."""
import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class LogEntry:
    timestamp: float
    level: str
    source: str
    message: str


class EventLog:
    def __init__(self, max_entries=500):
        self._entries = deque(maxlen=max_entries)
        self._lock = threading.Lock()
        self._version = 0

    @property
    def version(self):
        """Меняется при каждом изменении журнала."""
        return self._version

    def add(self, level, source, message):
        with self._lock:
            self._entries.append(LogEntry(time.time(), level, source, message))
            self._version += 1

    def entries(self):
        with self._lock:
            return list(self._entries)

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._version += 1


EVENT_LOG = EventLog()
