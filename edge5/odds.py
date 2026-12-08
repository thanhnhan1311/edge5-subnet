"""Market odds adapters: the source of Edge5's main baseline.

BinancePredictionOdds polls the public market-data API of Binance Prediction's
"BTC Up or Down 5m" event once a second. The request and parsing logic is adapted
from the founder's pre-existing data collector (disclosed in the README).

Note: binance.com APIs are not reachable from some regions (for example US hosts).
Run the validator where they are, or use --odds none to fall back to the formula.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Optional

import httpx

from .oracle import SyntheticPricePath
from .scoring import MarketQuote, formula_baseline

log = logging.getLogger("edge5.odds")

BINANCE_PREDICTION_URL = ("https://www.binance.com/bapi/defi/v1/public/wallet-direct/"
                          "prediction/web/market/event/detail")
EVENT_SLUG = "btc-up-or-down-5m"


def _maybe_json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def parse_binance_event(d: dict) -> Optional[tuple[int, float, float]]:
    """(round_start_s, up_price, down_price) from an event-detail payload."""
    d = _maybe_json(d)
    m = (d.get("ungroupedMarkets") or [{}])[0]
    m = _maybe_json(m) or {}
    outs = {o.get("name"): o for o in (m.get("outcomes") or [])}
    up, dn = outs.get("Up") or {}, outs.get("Down") or {}
    try:
        return int(d["startDate"]) // 1000, float(up["price"]), float(dn["price"])
    except (KeyError, TypeError, ValueError):
        return None


class NullOdds:
    """No market source: the validator always uses the formula baseline."""

    async def run(self) -> None:
        while True:
            await asyncio.sleep(3600)

    def quote_at(self, ws: int, at_ts: float) -> Optional[MarketQuote]:
        return None


class BinancePredictionOdds:
    def __init__(self, keep: int = 3600):
        self.records: deque[tuple[float, int, float, float]] = deque(maxlen=keep)

    async def _poll(self, client: httpx.AsyncClient) -> None:
        r = await client.post(BINANCE_PREDICTION_URL, json={"eventSlug": EVENT_SLUG})
        j = r.json()
        if j.get("code") != "000000":
            raise RuntimeError(f"api code {j.get('code')}: {j.get('message')}")
        parsed = parse_binance_event(j["data"])
        if parsed:
            self.records.append((time.time(), *parsed))

    async def run(self) -> None:
        headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 edge5-validator"}
        async with httpx.AsyncClient(timeout=0.9, headers=headers) as client:
            while True:
                start = time.time()
                try:
                    await self._poll(client)
                except Exception as e:
                    log.warning("odds poll failed: %s", e)
                await asyncio.sleep(max(0.05, 1.0 - (time.time() - start)))

    def quote_at(self, ws: int, at_ts: float) -> Optional[MarketQuote]:
        """Latest quote for window ws observed at or before at_ts."""
        for ts, round_start, up, dn in reversed(self.records):
            if ts <= at_ts and round_start == ws and up + dn > 0:
                return MarketQuote(p_up=up / (up + dn), ts=ts, overround=abs(up + dn - 1.0))
        return None


class SyntheticOdds:
    """Local demo market: the formula fair value, nudged slightly toward the true
    synthetic outcome (a market that knows a little more than the formula), plus noise."""

    def __init__(self, path: SyntheticPricePath, window_s: int, nudge: float = 0.03,
                 noise: float = 0.02):
        self.path, self.window_s, self.nudge, self.noise = path, window_s, nudge, noise

    async def run(self) -> None:
        while True:
            await asyncio.sleep(3600)

    def quote_at(self, ws: int, at_ts: float) -> Optional[MarketQuote]:
        s_open, s_now = self.path.price(ws), self.path.price(at_ts)
        s_close = self.path.price(ws + self.window_s)
        if not s_open or not s_now or not s_close:
            return None
        b = formula_baseline(s_now, s_open, self.path.sigma_per_s, ws + self.window_s - at_ts)
        toward = self.nudge if s_close > s_open else -self.nudge
        bucket = ws * 31 + int((at_ts - ws) // 10)        # market error drifts every 10 s
        wobble = self.noise * (((bucket * 2654435761) % 1000) / 500.0 - 1.0)
        return MarketQuote(p_up=min(0.99, max(0.01, b + toward + wobble)), ts=at_ts, overround=0.02)
