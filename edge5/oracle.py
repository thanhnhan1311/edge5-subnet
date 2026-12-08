"""Reference price: 1-second median of BTC spot across four exchanges.

The oracle polls public REST tickers once a second and keeps two hours of samples.
A sample counts only when at least MIN_VENUES exchanges answered, so one bad or
manipulated venue cannot move the reference price.
"""
from __future__ import annotations

import asyncio
import bisect
import logging
import math
import random
import statistics
import time
from collections import deque
from typing import Optional

import httpx

from . import config

log = logging.getLogger("edge5.oracle")


async def _binance(c: httpx.AsyncClient) -> float:
    r = await c.get("https://api.binance.com/api/v3/ticker/price", params={"symbol": "BTCUSDT"})
    return float(r.json()["price"])


async def _coinbase(c: httpx.AsyncClient) -> float:
    r = await c.get("https://api.exchange.coinbase.com/products/BTC-USD/ticker")
    return float(r.json()["price"])


async def _okx(c: httpx.AsyncClient) -> float:
    r = await c.get("https://www.okx.com/api/v5/market/ticker", params={"instId": "BTC-USDT"})
    return float(r.json()["data"][0]["last"])


async def _kraken(c: httpx.AsyncClient) -> float:
    r = await c.get("https://api.kraken.com/0/public/Ticker", params={"pair": "XBTUSD"})
    result = r.json()["result"]
    return float(next(iter(result.values()))["c"][0])


VENUES = {"binance": _binance, "coinbase": _coinbase, "okx": _okx, "kraken": _kraken}


class PriceOracle:
    def __init__(self, venues: Optional[list[str]] = None, min_venues: Optional[int] = None,
                 keep_s: int = 7200):
        self.venues = {k: VENUES[k] for k in (venues or list(VENUES))}
        self.min_venues = config.MIN_VENUES if min_venues is None else min_venues
        self.min_venues = min(self.min_venues, len(self.venues))
        self.keep_s = keep_s
        self.ts: deque[int] = deque()
        self.px: deque[float] = deque()

    async def _sample(self, client: httpx.AsyncClient) -> None:
        t = int(round(time.time()))
        results = await asyncio.gather(*(f(client) for f in self.venues.values()),
                                       return_exceptions=True)
        prices = [p for p in results if isinstance(p, float) and p > 0]
        if len(prices) < self.min_venues:
            log.warning("only %d/%d venues answered at %d", len(prices), len(self.venues), t)
            return
        if self.ts and self.ts[-1] == t:
            return
        self.ts.append(t)
        self.px.append(statistics.median(prices))
        while self.ts and self.ts[0] < t - self.keep_s:
            self.ts.popleft()
            self.px.popleft()

    async def run(self) -> None:
        async with httpx.AsyncClient(timeout=0.8, headers={"User-Agent": "edge5-oracle"}) as client:
            while True:
                start = time.time()
                try:
                    await self._sample(client)
                except Exception as e:  # never let the oracle die
                    log.warning("oracle sample failed: %s", e)
                await asyncio.sleep(max(0.05, config.ORACLE_POLL_S - (time.time() - start)))

    def price_at(self, ts: float, tol: float = 2.0) -> Optional[float]:
        """Median price at the sample nearest ts, if one exists within tol seconds."""
        if not self.ts:
            return None
        ts_list = list(self.ts)
        i = bisect.bisect_left(ts_list, ts)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(ts_list) and abs(ts_list[j] - ts) <= tol:
                if best is None or abs(ts_list[j] - ts) < abs(ts_list[best] - ts):
                    best = j
        return None if best is None else list(self.px)[best]

    def sigma(self, ts: float) -> Optional[float]:
        """Per-second realized volatility over VOL_LOOKBACK_S before ts."""
        pts = [(t, p) for t, p in zip(self.ts, self.px) if ts - config.VOL_LOOKBACK_S <= t <= ts]
        if len(pts) < config.MIN_VOL_SAMPLES:
            return None
        ss = dt = 0.0
        for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
            if t1 > t0:
                ss += math.log(p1 / p0) ** 2
                dt += t1 - t0
        return math.sqrt(ss / dt) if dt > 0 and ss > 0 else None


class SyntheticPricePath:
    """Deterministic random-walk price for local demos: every process that uses the
    same seed and start time sees the same path, including the future."""

    def __init__(self, seed: int, start: int, hours: float = 6.0, s0: float = 90_000.0,
                 sigma_per_s: float = 0.0004):
        rng = random.Random(seed)
        self.start = int(start)
        self.sigma_per_s = sigma_per_s
        n = int(hours * 3600)
        logp = [math.log(s0)]
        for _ in range(n):
            logp.append(logp[-1] + rng.gauss(0.0, sigma_per_s))
        self.logp = logp

    def price(self, ts: float) -> Optional[float]:
        i = int(round(ts)) - self.start
        if 0 <= i < len(self.logp):
            return math.exp(self.logp[i])
        return None


class SyntheticOracle:
    """Same interface as PriceOracle, backed by a SyntheticPricePath."""

    def __init__(self, path: SyntheticPricePath):
        self.path = path

    async def run(self) -> None:
        while True:
            await asyncio.sleep(3600)

    def price_at(self, ts: float, tol: float = 2.0) -> Optional[float]:
        return self.path.price(min(ts, time.time()))

    def sigma(self, ts: float) -> Optional[float]:
        return self.path.sigma_per_s
