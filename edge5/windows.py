"""Time helpers: UTC-aligned windows and their checkpoints."""
from datetime import datetime, timezone

from . import config


def window_start(ts: float) -> int:
    """Start (unix seconds) of the window containing ts."""
    return int(ts // config.WINDOW_S) * config.WINDOW_S


def next_window_start(ts: float) -> int:
    return window_start(ts) + config.WINDOW_S


def checkpoint_times(ws: int):
    """(checkpoint_s, unix time) pairs for a window."""
    return [(c, ws + c) for c in config.CHECKPOINTS_S]


def deadline(ws: int, checkpoint_s: int) -> float:
    return ws + checkpoint_s + config.DEADLINE_S


def iso(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    if float(ts).is_integer():
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
