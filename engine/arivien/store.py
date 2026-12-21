"""SQLite alert log, so history survives restarts and can be exported."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id TEXT NOT NULL,
    rule_name TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    camera TEXT,
    message TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    acked_at REAL
);
CREATE INDEX IF NOT EXISTS alerts_started ON alerts(started_at);
"""

COLUMNS = ["id", "rule_id", "rule_name", "rule_type", "severity", "camera",
           "message", "started_at", "ended_at", "acked_at"]


class AlertStore:
    """Alert sink that persists every alert and its resolution."""

    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        # Alerts left open by a crash or restart can't be trusted any more.
        with self.lock, self.db:
            self.db.execute("UPDATE alerts SET ended_at = started_at WHERE ended_at IS NULL")

    def alert_raised(self, alert, rule) -> None:
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO alerts (rule_id, rule_name, rule_type, severity, camera, message, started_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (alert.rule_id, alert.rule_name, alert.rule_type, alert.severity,
                 alert.camera, alert.message, alert.started_at),
            )
            alert.id = cur.lastrowid

    def alert_cleared(self, alert, rule) -> None:
        self._update(alert)

    def alert_acked(self, alert) -> None:
        self._update(alert)

    def _update(self, alert) -> None:
        if alert.id is None:
            return
        with self.lock, self.db:
            self.db.execute(
                "UPDATE alerts SET ended_at = ?, acked_at = ? WHERE id = ?",
                (alert.ended_at, alert.acked_at, alert.id),
            )

    def recent(self, limit: int = 100, since: float | None = None) -> list[dict[str, Any]]:
        sql = f"SELECT {', '.join(COLUMNS)} FROM alerts"
        args: list[Any] = []
        if since is not None:
            sql += " WHERE started_at >= ?"
            args.append(since)
        sql += " ORDER BY started_at DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            return [dict(zip(COLUMNS, row)) for row in self.db.execute(sql, args)]

    def export(self, since: float | None = None, until: float | None = None,
               limit: int = 100_000) -> list[dict[str, Any]]:
        """Alerts in time order for the audit log (oldest first)."""
        sql = f"SELECT {', '.join(COLUMNS)} FROM alerts WHERE 1=1"
        args: list[Any] = []
        if since is not None:
            sql += " AND started_at >= ?"
            args.append(since)
        if until is not None:
            sql += " AND started_at < ?"
            args.append(until)
        sql += " ORDER BY started_at ASC, id ASC LIMIT ?"
        args.append(limit)
        with self.lock:
            return [dict(zip(COLUMNS, row)) for row in self.db.execute(sql, args)]
