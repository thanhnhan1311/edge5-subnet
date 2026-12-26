"""Edge5 scoring: baseline, per-prediction score, skill and weights.

    b = market-implied P(up) at the deadline, or the formula fallback
        Phi( ln(S_t / S_open) / (sigma * sqrt(T_close - t)) )
    s = (b - y)^2 - (p - y)^2          (Brier improvement over the baseline)
    skill = exponential moving average of s per hotkey (half-life in predictions)
    edge  = skill - z * standard_error(skill)   (a one-sided lower confidence bound)
    The same score is also kept against the formula alone, s_f = (f - y)^2 - (p - y)^2,
    and a miner's edge is the smaller of the two lower bounds: it must beat the market
    AND the public formula. Copying either reference therefore earns nothing.
    weight_i = max(0, edge_i) over eligible miners, normalized; all weight to the burn
               uid when no eligible miner has an edge clearly above zero.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Optional, Sequence

from . import config
from .protocol import clip_p


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def formula_baseline(s_now: float, s_open: float, sigma_per_s: float, remaining_s: float) -> float:
    """Driftless fair value that the window closes above its open."""
    if s_now <= 0 or s_open <= 0:
        return 0.5
    remaining_s = max(remaining_s, 1.0)
    if not sigma_per_s or sigma_per_s <= 0:
        return 0.5 if s_now == s_open else (config.P_MAX if s_now > s_open else config.P_MIN)
    z = math.log(s_now / s_open) / (sigma_per_s * math.sqrt(remaining_s))
    return clip_p(norm_cdf(z))


@dataclass
class MarketQuote:
    p_up: float          # market-implied probability of Up (normalized mid)
    ts: float            # unix seconds the quote was observed
    overround: float     # |p_up_price + p_down_price - 1|, a spread proxy


def choose_baseline(quote: Optional[MarketQuote], at_ts: float, formula_b: float) -> tuple[float, str]:
    """Market odds when fresh and tight enough, otherwise the formula."""
    if quote is not None:
        fresh = 0 <= at_ts - quote.ts <= config.MARKET_MAX_AGE_S
        tight = quote.overround <= config.MARKET_MAX_OVERROUND
        if fresh and tight:
            return clip_p(quote.p_up), "market"
    return clip_p(formula_b), "formula"


def improvement(p: float, b: float, y: int) -> float:
    """Brier-score improvement of prediction p over baseline b for outcome y."""
    p = clip_p(p)
    b = clip_p(b)
    return (b - y) ** 2 - (p - y) ** 2


class SkillTracker:
    """EMA of score (and of score squared) per hotkey, persisted as JSON.

    The EMA starts at zero, so the mean is bias-corrected by 1 - r**n. The standard error
    treats scores as independent with the EMA's weights: se = sd * sqrt(sum w^2) / sum w.
    """

    def __init__(self, path: Optional[str] = None, half_life: Optional[int] = None):
        self.path = path
        hl = half_life or config.HALF_LIFE_PREDICTIONS
        self.alpha = 1.0 - 0.5 ** (1.0 / hl)
        self.state: dict[str, dict] = {}
        if path and os.path.exists(path):
            with open(path) as f:
                self.state = json.load(f)

    @property
    def needs_rebuild(self) -> bool:
        """True for state saved before the second moment was tracked."""
        return any("ema2" not in st for st in self.state.values())

    def reset(self) -> None:
        self.state = {}

    def update(self, hotkey: str, s: float) -> None:
        st = self.state.setdefault(hotkey, {"ema": 0.0, "ema2": 0.0, "n": 0})
        a = self.alpha
        st["ema"] = (1.0 - a) * st["ema"] + a * s
        st["ema2"] = (1.0 - a) * st.get("ema2", 0.0) + a * s * s
        st["n"] += 1

    def skill(self, hotkey: str) -> tuple[float, int]:
        st = self.state.get(hotkey)
        return (st["ema"], st["n"]) if st else (0.0, 0)

    def stats(self, hotkey: str) -> tuple[float, float, int]:
        """(bias-corrected mean score, its standard error, number of scores)."""
        st = self.state.get(hotkey)
        if not st or st["n"] == 0:
            return 0.0, float("inf"), 0
        n, a = st["n"], self.alpha
        r = 1.0 - a
        norm = 1.0 - r ** n                       # sum of EMA weights
        mean = st["ema"] / norm
        var = max(0.0, st.get("ema2", 0.0) / norm - mean * mean)
        if a >= 1.0:
            ratio = 1.0
        else:
            ratio = a * math.sqrt((1.0 - r ** (2 * n)) / (1.0 - r * r)) / norm
        return mean, math.sqrt(var) * ratio, n

    def edge(self, hotkey: str, z: Optional[float] = None) -> float:
        """Lower confidence bound on skill: mean - z * standard error."""
        z = config.EDGE_Z if z is None else z
        mean, se, n = self.stats(hotkey)
        return mean - z * se if n else 0.0

    def forget_missing(self, live_hotkeys) -> None:
        """Drop hotkeys that are no longer registered, so a re-registered uid starts fresh."""
        live = set(live_hotkeys)
        for hk in list(self.state):
            if hk not in live:
                del self.state[hk]

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.path)


def combined_edge(hotkey: str, tracker: SkillTracker, guards: Sequence[SkillTracker] = (),
                  z: Optional[float] = None) -> float:
    """Smallest lower confidence bound across the main baseline and every guard reference."""
    return min([tracker.edge(hotkey, z)] + [g.edge(hotkey, z) for g in guards])


def compute_weights(uid_hotkeys: dict[int, str], tracker: SkillTracker, burn_uid: int,
                    min_scored: Optional[int] = None, z: Optional[float] = None,
                    guards: Sequence[SkillTracker] = ()) -> dict[int, float]:
    """Normalized weights from the positive edge of eligible miners, or all to burn_uid.

    A miner is paid only when its skill sits z standard errors above zero, so a
    market copier or formula miner that drifts slightly positive by luck is not paid.
    With guards (skill against other public references, such as the formula), the
    miner must also clear zero against each of them, with enough scores in each.
    """
    min_scored = config.MIN_SCORED if min_scored is None else min_scored
    raw = {}
    for uid, hk in uid_hotkeys.items():
        if any(t.skill(hk)[1] < min_scored for t in (tracker, *guards)):
            continue
        e = combined_edge(hk, tracker, guards, z)
        if e > 0:
            raw[uid] = e
    total = sum(raw.values())
    if total <= 0:
        return {burn_uid: 1.0}
    return {uid: v / total for uid, v in raw.items()}


def ensemble(predictions: dict[int, float], weights: dict[int, float], fallback: float) -> float:
    """Weight-averaged miner probability; the baseline when no paid miner answered."""
    num = den = 0.0
    for uid, w in weights.items():
        if uid in predictions and w > 0:
            num += w * clip_p(predictions[uid])
            den += w
    return clip_p(num / den) if den > 0 else clip_p(fallback)
