"""The fleet's state on disk. One write() is one transaction: all of it lands, or none of it."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .contracts import FleetError

VERSION = 1
KINDS = ("phones", "loans", "tickets", "meta")          # each row is one record as JSON; `ended` is set once it is over
HISTORY = ("at", "what", "phone", "loan", "ticket", "project", "android", "seconds", "free_gb", "cpu_below_70_s", "note")


class Store:
    def __init__(self, path: Path):
        self.path = path
        try:
            if str(path) != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=10)
        except (OSError, sqlite3.Error) as e:
            raise self._error(e) from e
        try:
            found = self.db.execute("PRAGMA user_version").fetchone()[0]
            if found > VERSION:
                raise FleetError(f"{path} was written by a newer phone fleet manager. Update this one.")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")      # a loan must survive a power cut, and writes are few
            if found < VERSION:
                self.db.execute("BEGIN IMMEDIATE")
                for kind in KINDS:
                    self.db.execute(f"CREATE TABLE {kind} (id TEXT PRIMARY KEY, data TEXT NOT NULL, ended REAL)")
                self.db.execute(f"CREATE TABLE history (n INTEGER PRIMARY KEY, {', '.join(HISTORY)})")
                self.db.execute("CREATE INDEX history_what ON history (what, n)")
                self.db.execute(f"PRAGMA user_version={VERSION}")
                self.db.execute("COMMIT")
        except sqlite3.Error as e:
            self.db.close()
            raise self._error(e) from e
        except FleetError:
            self.db.close()
            raise

    def _error(self, e: Exception) -> FleetError:
        full = "full" in str(e)
        return FleetError(f"Cannot use {self.path}: {e}. " + ("Free some disk space; it works again by itself." if full else
                          "Check that the folder can be written to and the file is not damaged."))

    def live(self) -> dict[tuple[str, str], str]:
        """Everything that is not over: {(kind, id): JSON}."""
        return {(kind, i): data for kind in KINDS for i, data in self._read(f"SELECT id, data FROM {kind} WHERE ended IS NULL")}

    def get(self, kind: str, id: str) -> str | None:
        rows = self._read(f"SELECT data FROM {kind} WHERE id = ?", (id,))
        return rows[0][0] if rows else None

    def history(self, what: str, last: int = 50) -> list[dict]:
        """Newest last."""
        rows = self._read(f"SELECT {', '.join(HISTORY)} FROM history WHERE what = ? ORDER BY n DESC LIMIT ?", (what, last))
        return [dict(zip(HISTORY, r)) for r in reversed(rows)]

    def _read(self, sql: str, args=()) -> list[tuple]:
        try:
            return self.db.execute(sql, args).fetchall()
        except sqlite3.Error as e:
            raise self._error(e) from e

    def write(self, rows: list[tuple[str, str, str, float | None]], drop: list[tuple[str, str]] = (), history: list[dict] = (),
              forget_before: float | None = None) -> None:
        """rows: (kind, id, JSON, ended or None). forget_before: ended rows older than this go."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
            for kind, i, data, ended in rows:
                self.db.execute(f"INSERT OR REPLACE INTO {kind} VALUES (?, ?, ?)", (i, data, ended))
            for kind, i in drop:
                self.db.execute(f"DELETE FROM {kind} WHERE id = ?", (i,))
            if history:
                self.db.executemany(f"INSERT INTO history ({', '.join(HISTORY)}) VALUES ({', '.join('?' * len(HISTORY))})",
                                    [[h.get(c) for c in HISTORY] for h in history])
            if forget_before is not None:
                for kind in KINDS:
                    self.db.execute(f"DELETE FROM {kind} WHERE ended < ?", (forget_before,))
            self.commit()
        except BaseException as e:
            try:
                if self.db.in_transaction:          # a full disk may have ended it already
                    self.db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if isinstance(e, sqlite3.Error):
                raise self._error(e) from e
            raise

    def commit(self) -> None:                       # its own method so the crash tests can end the manager around it
        self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()
