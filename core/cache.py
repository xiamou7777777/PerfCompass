# -*- coding: utf-8 -*-
"""Bounded process-local TTL cache with single-flight loading, never stores tokens."""
from __future__ import annotations

import copy
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable


class RequestCache:
    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._data = {}
        self._pending = {}

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def get_or_load(self, key: Any, ttl: float, loader: Callable[[], Any],
                    force: bool = False) -> Any:
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if not force and hit and hit[0] > now:
                value = hit[1]
                owner = None
            else:
                future = self._pending.get(key)
                owner = future is None
                if owner:
                    future = Future()
                    self._pending[key] = future
                value = None
        if owner is None:
            return copy.deepcopy(value)
        if not owner:
            return copy.deepcopy(future.result())
        try:
            value = loader()
            with self._lock:
                self._data[key] = (time.monotonic() + ttl, value)
                if len(self._data) > self.max_entries:
                    for k in sorted(self._data, key=lambda x: self._data[x][0])[:max(1, self.max_entries // 4)]:
                        self._data.pop(k, None)
            future.set_result(value)
            return copy.deepcopy(value)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                if self._pending.get(key) is future:
                    self._pending.pop(key, None)


class SingleFlight:
    """Only one caller performs work for a key; failures are not cached."""
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending = {}

    def run(self, key: Any, loader: Callable[[], Any]) -> Any:
        with self._lock:
            future = self._pending.get(key)
            owner = future is None
            if owner:
                future = Future()
                self._pending[key] = future
        if not owner:
            return future.result()
        try:
            result = loader()
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                if self._pending.get(key) is future:
                    self._pending.pop(key, None)


class BatchClients:
    """One initialized client per worker thread and batch, always closed at batch end."""
    def __init__(self, factory: Callable[[], Any]) -> None:
        self.factory = factory
        self.local = threading.local()
        self._lock = threading.Lock()
        self._clients = []

    def get(self):
        client = getattr(self.local, 'client', None)
        if client is None:
            client = self.factory()
            self.local.client = client
            with self._lock:
                self._clients.append(client)
        return client

    def close(self) -> None:
        for client in self._clients:
            client.close()
        self._clients.clear()
    
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
