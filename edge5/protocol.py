"""Wire format between validators and miners.

Validators POST a PredictRequest as JSON to <miner axon>/predict, signed with their
hotkey using Bittensor's btauth/1 signed-request headers. Miners answer with a
PredictResponse. Nothing else crosses the wire.
"""
from pydantic import BaseModel, Field

from . import config


class PredictRequest(BaseModel):
    version: int = config.PROTOCOL_VERSION
    asset: str = config.ASSET
    window_start: str = Field(..., description="UTC ISO time the window opened")
    checkpoint_s: int = Field(..., description="seconds after window_start")
    open_price: float = Field(..., description="reference opening price for the window")
    deadline: str = Field(..., description="UTC ISO time after which answers are ignored")


class PredictResponse(BaseModel):
    p_up: float = Field(..., description="probability the window closes above open_price")


def clip_p(p) -> float:
    """Clip to [P_MIN, P_MAX]; anything unusable becomes MISSING_P."""
    try:
        p = float(p)
    except (TypeError, ValueError):
        return config.MISSING_P
    if p != p:  # NaN
        return config.MISSING_P
    return min(config.P_MAX, max(config.P_MIN, p))
