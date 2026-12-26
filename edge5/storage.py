"""SQLite record of everything the validator saw: answers, baselines, outcomes."""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Optional

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
  window_start INTEGER, checkpoint INTEGER, uid INTEGER, hotkey TEXT,
  p REAL, answered INTEGER, PRIMARY KEY (window_start, checkpoint, uid));
CREATE TABLE IF NOT EXISTS checkpoints (
  window_start INTEGER, checkpoint INTEGER, baseline REAL, source TEXT,
  ensemble REAL, published_at REAL, formula REAL, PRIMARY KEY (window_start, checkpoint));
CREATE TABLE IF NOT EXISTS windows (
  window_start INTEGER PRIMARY KEY, open REAL, close REAL, y INTEGER, voided INTEGER);
CREATE TABLE IF NOT EXISTS skills (
  ts REAL, uid INTEGER, hotkey TEXT, ema REAL, n INTEGER, weight REAL, edge REAL,
  skill_formula REAL);
"""


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            # databases created before these columns existed
            for table, col in (("skills", "edge"), ("skills", "skill_formula"),
                               ("checkpoints", "formula")):
                cols = [r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")]
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} REAL")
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

    def add_checkpoint(self, ws: int, c: int, baseline: float, source: str, ensemble: float,
                       formula: Optional[float] = None) -> None:
        """formula: the public formula's value at the deadline, when prices allowed it."""
        self._exec("INSERT OR REPLACE INTO checkpoints (window_start, checkpoint, baseline, source, "
                   "ensemble, published_at, formula) VALUES (?,?,?,?,?,?,?)",
                   [(ws, c, baseline, source, ensemble, time.time(), formula)])

    def add_window(self, ws: int, open_px: float, close_px: Optional[float], y: Optional[int],
                   voided: bool) -> None:
        self._exec("INSERT OR REPLACE INTO windows VALUES (?,?,?,?,?)",
                   [(ws, open_px, close_px, y, int(voided))])

    def add_skills(self, rows: list[tuple]) -> None:
        """rows: (uid, hotkey, ema, n, weight[, edge[, skill_formula]])."""
        now = time.time()
        self._exec("INSERT INTO skills (ts, uid, hotkey, ema, n, weight, edge, skill_formula) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   [(now, *r[:5], r[5] if len(r) > 5 else None, r[6] if len(r) > 6 else None)
                    for r in rows])

    def latest_checkpoints(self, before_ts: float, limit: int = 20) -> list[dict]:
        rows = self._query(
            "SELECT window_start, checkpoint, baseline, source, ensemble, published_at "
            "FROM checkpoints WHERE published_at <= ? ORDER BY published_at DESC LIMIT ?",
            (before_ts, limit))
        keys = ("window_start", "checkpoint", "baseline", "source", "ensemble", "published_at")
        return [dict(zip(keys, r)) for r in rows]

    def latest_skills(self) -> list[dict]:
        rows = self._query(
            "SELECT uid, hotkey, ema, n, weight, edge, skill_formula, ts FROM skills "
            "WHERE ts = (SELECT MAX(ts) FROM skills) ORDER BY ema DESC")
        keys = ("uid", "hotkey", "skill", "scored", "weight", "edge", "skill_vs_formula", "ts")
        return [dict(zip(keys, r)) for r in rows]

    def skill_history(self, limit: int = 2000) -> list[dict]:
        rows = self._query("SELECT ts, uid, ema, n, edge FROM skills ORDER BY ts DESC LIMIT ?",
                           (limit,))
        # Rows written before the edge column hold the raw EMA, which starts at zero and
        # understates skill early on; bias-correct them so the chart has no jump.
        r = 0.5 ** (1.0 / config.HALF_LIFE_PREDICTIONS)
        out = []
        for t, u, e, n, edge in reversed(rows):
            if edge is None and n:
                e = e / (1.0 - r ** n)
            out.append({"ts": t, "uid": u, "skill": e})
        return out

    def window_rows(self, ws: int) -> tuple[Optional[tuple], list[tuple], list[tuple]]:
        win = self._query("SELECT open, close, y, voided FROM windows WHERE window_start=?", (ws,))
        cps = self._query("SELECT checkpoint, baseline FROM checkpoints WHERE window_start=?", (ws,))
        preds = self._query("SELECT checkpoint, uid, hotkey, p FROM predictions WHERE window_start=?",
                            (ws,))
        return (win[0] if win else None), cps, preds

    def scored_history(self):
        """Yield (hotkey, p, baseline, formula, y) in the order the validator scored them.

        formula is None for checkpoints recorded before the formula was stored, except
        where the baseline itself was the formula."""
        wins = self._query("SELECT window_start, y FROM windows "
                           "WHERE voided = 0 AND y IS NOT NULL ORDER BY window_start")
        for ws, y in wins:
            rows = self._query(
                "SELECT p.hotkey, p.p, c.baseline, c.source, c.formula FROM predictions p "
                "JOIN checkpoints c "
                "ON p.window_start = c.window_start AND p.checkpoint = c.checkpoint "
                "WHERE p.window_start = ? ORDER BY p.checkpoint, p.uid", (ws,))
            for hk, p, b, src, f in rows:
                if f is None and src == "formula":
                    f = b
                yield hk, p, b, f, y
