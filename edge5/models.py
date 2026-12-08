"""Miner models. A model is anything with `async predict(req) -> float`.

Built-in models:
  market    copy the live market odds (formula when no quote): the reference miner
  formula   volatility fair value from the miner's own price oracle
  random    uniform guess (a demo of what the mechanism refuses to pay)
  module.path:function   your own model; the function takes a PredictRequest and
            returns P(up), sync or async. It runs only on your machine and is never
            sent anywhere, so a private strategy stays private.
Local demo only:
  skilled   peeks at a synthetic future price with noise, to prove skill gets paid
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import random
import time

from . import config
from .odds import BinancePredictionOdds
from .oracle import PriceOracle, SyntheticPricePath
from .protocol import PredictRequest, clip_p
from .scoring import choose_baseline, formula_baseline
from .windows import parse_iso


class RandomModel:
    background: list = []

    async def predict(self, req: PredictRequest) -> float:
        return random.uniform(config.P_MIN, config.P_MAX)


class FormulaModel:
    def __init__(self, oracle=None):
        self.oracle = oracle or PriceOracle()
        self.background = [self.oracle.run()]

    async def predict(self, req: PredictRequest) -> float:
        now = time.time()
        ws = parse_iso(req.window_start)
        s_now = self.oracle.price_at(now)
        sigma = self.oracle.sigma(now)
        if s_now is None or sigma is None:
            return 0.5
        return formula_baseline(s_now, req.open_price, sigma, ws + config.WINDOW_S - now)


class MarketModel:
    """The reference miner: returns what the validator's baseline would be.

    It waits until shortly before the deadline so its copy of the market is as fresh as
    possible; even so it scores at or just below zero, because the validator prices the
    baseline at the deadline itself."""

    def __init__(self, odds=None, formula: FormulaModel | None = None, margin_s: float = 0.6):
        self.odds = odds or BinancePredictionOdds()
        self.formula = formula or FormulaModel()
        self.margin_s = margin_s
        self.background = [self.odds.run(), *self.formula.background]

    async def predict(self, req: PredictRequest) -> float:
        wait = parse_iso(req.deadline) - self.margin_s - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        now = time.time()
        ws = int(parse_iso(req.window_start))
        f_b = await self.formula.predict(req)
        b, _ = choose_baseline(self.odds.quote_at(ws, now), now, f_b)
        return b


class SkilledSyntheticModel:
    """Local demo only: reads the market, then leans toward a hint of the synthetic future
    that is right `accuracy` of the time. The lean is largest when the market is unsure
    (p near 0.5) and fades near 0 or 1. Proves that real skill receives weight."""

    def __init__(self, path: SyntheticPricePath, odds, accuracy: float = 0.8, lean: float = 0.15):
        self.path, self.odds, self.accuracy, self.lean = path, odds, accuracy, lean
        self.background = []

    async def predict(self, req: PredictRequest) -> float:
        ws = int(parse_iso(req.window_start))
        close = self.path.price(ws + config.WINDOW_S)
        quote = self.odds.quote_at(ws, time.time())
        if close is None or quote is None:
            return 0.5
        up = close > req.open_price
        if random.random() > self.accuracy:
            up = not up
        b = quote.p_up
        step = self.lean * 4.0 * b * (1.0 - b)
        return clip_p(b + (step if up else -step))


class CustomModel:
    def __init__(self, spec: str):
        module_name, _, fn_name = spec.partition(":")
        self.fn = getattr(importlib.import_module(module_name), fn_name or "predict")
        self.background = []

    async def predict(self, req: PredictRequest) -> float:
        out = self.fn(req)
        if inspect.isawaitable(out):
            out = await out
        return clip_p(out)


def build_model(name: str, synthetic_path: SyntheticPricePath | None = None):
    if name == "random":
        return RandomModel()
    if synthetic_path is not None and name in ("market", "formula", "skilled"):
        from .odds import SyntheticOdds
        from .oracle import SyntheticOracle
        oracle = SyntheticOracle(synthetic_path)
        if name == "formula":
            return FormulaModel(oracle)
        if name == "market":
            return MarketModel(SyntheticOdds(synthetic_path, config.WINDOW_S), FormulaModel(oracle))
        return SkilledSyntheticModel(synthetic_path, SyntheticOdds(synthetic_path, config.WINDOW_S))
    if name == "market":
        return MarketModel()
    if name == "formula":
        return FormulaModel()
    if ":" in name or "." in name:
        return CustomModel(name)
    raise ValueError(f"unknown model {name!r}")


async def run_background(model) -> None:
    tasks = [asyncio.create_task(c) for c in getattr(model, "background", [])]
    if tasks:
        await asyncio.gather(*tasks)
