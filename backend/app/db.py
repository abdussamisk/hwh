"""SQLite WAL persistence layer.

Reads use a small pool of aiosqlite connections (concurrent under WAL). Writes
use one dedicated sqlite3 connection guarded by an asyncio lock and executed
inline on the event loop thread: each micro-batch transaction is tiny, and
avoiding per-statement thread hops keeps multi-thousand-event ingestion fast
(especially on Windows).
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA busy_timeout = 5000",
    "PRAGMA foreign_keys = ON",
)


class _InlineCursor:
    """Awaitable-compatible wrapper around a synchronous sqlite3 cursor."""

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self._cursor.lastrowid

    async def fetchone(self) -> Any:
        return self._cursor.fetchone()

    async def fetchall(self) -> list[Any]:
        return self._cursor.fetchall()

    async def close(self) -> None:
        self._cursor.close()


class InlineWriteConnection:
    """Sync sqlite3 connection exposing the async methods used by callers.

    The coroutines never suspend; awaiting them runs the statement inline.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @property
    def total_changes(self) -> int:
        return self._conn.total_changes

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    async def execute(self, sql: str, params: Any = ()) -> _InlineCursor:
        return _InlineCursor(self._conn.execute(sql, params))

    async def executemany(self, sql: str, seq: Any) -> _InlineCursor:
        return _InlineCursor(self._conn.executemany(sql, seq))

    def begin_immediate(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self._conn.execute("COMMIT")

    def rollback(self) -> None:
        self._conn.execute("ROLLBACK")

    def close(self) -> None:
        self._conn.close()


class Database:
    """Single-writer, multi-reader SQLite WAL wrapper."""

    def __init__(self, path: str | Path, read_pool_size: int = 4) -> None:
        self.path = Path(path)
        self.read_pool_size = read_pool_size
        self._write_conn: InlineWriteConnection | None = None
        self._read_pool: asyncio.LifoQueue[aiosqlite.Connection] = asyncio.LifoQueue(
            maxsize=read_pool_size
        )
        self._write_lock = asyncio.Lock()
        self._closed = False

    async def _open_read_connection(self) -> aiosqlite.Connection:
        conn = await aiosqlite.connect(str(self.path), isolation_level=None)
        conn.row_factory = aiosqlite.Row
        for pragma in PRAGMAS:
            await conn.execute(pragma)
        return conn

    async def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.row_factory = sqlite3.Row
        for pragma in PRAGMAS:
            raw.execute(pragma)
        raw.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self._write_conn = InlineWriteConnection(raw)
        for _ in range(self.read_pool_size):
            conn = await self._open_read_connection()
            self._read_pool.put_nowait(conn)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        while not self._read_pool.empty():
            conn = self._read_pool.get_nowait()
            await conn.close()
        if self._write_conn is not None:
            self._write_conn.close()
            self._write_conn = None

    @asynccontextmanager
    async def write_tx(self) -> AsyncIterator[InlineWriteConnection]:
        if self._write_conn is None:
            raise RuntimeError("Database not initialized")
        async with self._write_lock:
            conn = self._write_conn
            conn.begin_immediate()
            try:
                yield conn
            except BaseException:
                try:
                    if conn.in_transaction:
                        conn.rollback()
                except Exception:
                    pass
                raise
            else:
                conn.commit()

    @asynccontextmanager
    async def read(self) -> AsyncIterator[aiosqlite.Connection]:
        if self._closed:
            raise RuntimeError("Database closed")
        conn = await self._read_pool.get()
        try:
            yield conn
        finally:
            self._read_pool.put_nowait(conn)

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        async with self.read() as conn:
            cursor = await conn.execute(sql, params)
            row = await cursor.fetchone()
            await cursor.close()
            return dict(row) if row is not None else None

    async def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        async with self.read() as conn:
            cursor = await conn.execute(sql, params)
            rows = await cursor.fetchall()
            await cursor.close()
            return [dict(row) for row in rows]

    async def journal_mode(self) -> str:
        row = await self.fetch_one("PRAGMA journal_mode")
        if not row:
            return "unknown"
        return str(next(iter(row.values()))).lower()

    async def table_names(self) -> list[str]:
        rows = await self.fetch_all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [row["name"] for row in rows]


async def fetch_one(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    cursor = await conn.execute(sql, params)
    row = await cursor.fetchone()
    await cursor.close()
    return dict(row) if row is not None else None


async def fetch_all(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cursor = await conn.execute(sql, params)
    rows = await cursor.fetchall()
    await cursor.close()
    return [dict(row) for row in rows]


async def execute(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> int:
    cursor = await conn.execute(sql, params)
    rowcount = cursor.rowcount
    await cursor.close()
    return rowcount
