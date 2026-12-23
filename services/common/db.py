"""SQLite layer — ONE shared connection per service process + a global lock.

Why: per-request connections + uvicorn keeping exception tracebacks alive
leaked write locks ("database is locked"). A single shared connection in
autocommit mode, serialized by db.LOCK, removes cross-connection locking
entirely. Endpoints keep calling conn()/commit()/close() as before — close()
is a deliberate no-op here.
"""
import os
import sqlite3
import threading

LOCK = threading.RLock()          # serializes SQLite statements
REQUEST_LOCK = threading.Lock()   # serializes requests (middleware) — DISTINCT
                                  # lock: sharing LOCK across the event-loop
                                  # thread and worker threads deadlocks.
_conns: dict[str, sqlite3.Connection] = {}


class ConnProxy:
    """Transparent wrapper: commit()/close() are no-ops, everything else passes
    through to the shared connection (statement-serialized by db.LOCK in the
    service middleware)."""
    __slots__ = ("_c",)

    def __init__(self, c: sqlite3.Connection):
        object.__setattr__(self, "_c", c)

    def execute(self, *a, **k):
        with LOCK:
            return self._c.execute(*a, **k)

    def executemany(self, *a, **k):
        with LOCK:
            return self._c.executemany(*a, **k)

    def executescript(self, *a, **k):
        with LOCK:
            return self._c.executescript(*a, **k)

    def commit(self):
        pass  # autocommit mode

    def rollback(self):
        pass

    def close(self):
        pass  # shared connection: never closed per-request

    def __enter__(self):
        with LOCK:
            self._c.__enter__()
        return self

    def __exit__(self, *exc):
        with LOCK:
            return self._c.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._c, name)

    def __iter__(self):
        with LOCK:
            return iter(self._c)


def connect(path: str) -> ConnProxy:
    with LOCK:
        if path not in _conns:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            c = sqlite3.connect(path, check_same_thread=False, timeout=30,
                                isolation_level=None)  # autocommit
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA busy_timeout=30000")
            _conns[path] = c
        return ConnProxy(_conns[path])


def install_serialization_middleware(app):
    """Serialize every request through REQUEST_LOCK — one writer at a time
    per service. POC traffic levels make this a non-issue and it removes
    every read-modify-write race (gate state, token issuance, assessments).

    IMPORTANT: the lock must NOT be acquired with a plain `with` on the
    event-loop thread — blocking there stalls every other coroutine
    (healthz, heartbeats) behind the in-flight request and, under
    concurrent load, turns a slow write into a 30s+ queue of 504s.
    Acquisition happens in an executor thread with a bounded timeout;
    a request that can't get the lock in time fails fast with 503
    instead of hanging the whole service."""
    import asyncio

    @app.middleware("http")
    async def _serialize(request, call_next):
        loop = asyncio.get_running_loop()

        def _try_acquire():
            return REQUEST_LOCK.acquire(timeout=8)

        ok = await loop.run_in_executor(None, _try_acquire)
        if not ok:
            from fastapi import HTTPException
            raise HTTPException(503, "server busy, retry shortly")
        try:
            return await call_next(request)
        finally:
            REQUEST_LOCK.release()