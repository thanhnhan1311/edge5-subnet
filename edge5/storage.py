"""SQLite record of everything the validator saw: answers, baselines, outcomes."""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
  window_start INTEGER, checkpoint INTEGER, uid INTEGER, hotkey TEXT,
  p REAL, answered INTEGER, PRIMARY KEY (window_start, checkpoint, uid));
CREATE TABLE IF NOT EXISTS checkpoints (
  window_start INTEGER, checkpoint INTEGER, baseline REAL, source TEXT,
  ensemble REAL, published_at REAL, PRIMARY KEY (window_start, checkpoint));
CREATE TABLE IF NOT EXISTS windows (
  window_start INTEGER PRIMARY KEY, open REAL, close REAL, y INTEGER, voided INTEGER);
CREATE TABLE IF NOT EXISTS skills (
  ts REAL, uid INTEGER, hotkey TEXT, ema REAL, n INTEGER, weight REAL);
"""


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def _exec(self, sql: str, rows) -> None:
        with self.lock:
            self.conn.executemany(sql, rows)
            self.conn.commit()

    def _query(self, sql: str, args=()) -> list[tuple]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def add_predictions(self, ws: int, c: int, rows: list[tuple[int, str, float, bool]]) -> None:
        self._exec("INSERT OR REPLACE INTO predictions VALUES (?,?,?,?,?,?)",
                   [(ws, c, uid, hk, p, int(ok)) for uid, hk, p, ok in rows])

    def add_checkpoint(self, ws: int, c: int, baseline: float, source: str, ensemble: float) -> None:
        self._exec("INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?,?,?)",
                   [(ws, c, baseline, source, ensemble, time.time())])

    def add_window(self, ws: int, open_px: float, close_px: Optional[float], y: Optional[int],
                   voided: bool) -> None:
        self._exec("INSERT OR REPLACE INTO windows VALUES (?,?,?,?,?)",
                   [(ws, open_px, close_px, y, int(voided))])

    def add_skills(self, rows: list[tuple[int, str, float, int, float]]) -> None:
        now = time.time()
        self._exec("INSERT INTO skills VALUES (?,?,?,?,?,?)",
                   [(now, uid, hk, ema, n, w) for uid, hk, ema, n, w in rows])

    def latest_checkpoints(self, before_ts: float, limit: int = 20) -> list[dict]:
        rows = self._query(
            "SELECT window_start, checkpoint, baseline, source, ensemble, published_at "
            "FROM checkpoints WHERE published_at <= ? ORDER BY published_at DESC LIMIT ?",
            (before_ts, limit))
        keys = ("window_start", "checkpoint", "baseline", "source", "ensemble", "published_at")
        return [dict(zip(keys, r)) for r in rows]

    def latest_skills(self) -> list[dict]:
        rows = self._query(
            "SELECT uid, hotkey, ema, n, weight, ts FROM skills "
            "WHERE ts = (SELECT MAX(ts) FROM skills) ORDER BY ema DESC")
        keys = ("uid", "hotkey", "skill", "scored", "weight", "ts")
        return [dict(zip(keys, r)) for r in rows]

    def skill_history(self, limit: int = 2000) -> list[dict]:
        rows = self._query("SELECT ts, uid, ema FROM skills ORDER BY ts DESC LIMIT ?", (limit,))
        return [{"ts": t, "uid": u, "skill": e} for t, u, e in reversed(rows)]

    def window_rows(self, ws: int) -> tuple[Optional[tuple], list[tuple], list[tuple]]:
        win = self._query("SELECT open, close, y, voided FROM windows WHERE window_start=?", (ws,))
        cps = self._query("SELECT checkpoint, baseline FROM checkpoints WHERE window_start=?", (ws,))
        preds = self._query("SELECT checkpoint, uid, hotkey, p FROM predictions WHERE window_start=?",
                            (ws,))
        return (win[0] if win else None), cps, preds
