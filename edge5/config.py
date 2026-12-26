"""Edge5 constants. Every value can be overridden with an EDGE5_<NAME> environment
variable, which the local demo uses to shrink windows from 5 minutes to 30 seconds."""
import os


def _env(name, default, cast):
    raw = os.environ.get(f"EDGE5_{name}")
    return default if raw is None else cast(raw)


def _tuple_of_ints(raw):
    return tuple(int(x) for x in raw.split(",") if x.strip())


PROTOCOL_VERSION = 1
PREDICT_PATH = "/predict"
ASSET = "BTC"

# Windows and checkpoints
WINDOW_S = _env("WINDOW_S", 300, int)                      # 5-minute windows aligned to UTC
CHECKPOINTS_S = _env("CHECKPOINTS_S", (0, 60, 120, 180, 240), _tuple_of_ints)
DEADLINE_S = _env("DEADLINE_S", 2.0, float)                # answer within 2 s of a checkpoint

# Predictions
P_MIN = 0.01
P_MAX = 0.99
MISSING_P = 0.5                                            # late, missing or malformed answers

# Skill and weights
HALF_LIFE_PREDICTIONS = _env("HALF_LIFE", 1440, int)       # one day of predictions
MIN_SCORED = _env("MIN_SCORED", 1000, int)                 # about 17 hours before any weight
WEIGHTS_EVERY_S = _env("WEIGHTS_EVERY_S", 3600, int)       # set weights hourly
EDGE_Z = _env("EDGE_Z", 2.0, float)                        # pay only skill this many standard errors above 0
FORMULA_GUARD = _env("FORMULA_GUARD", 1, int)              # 1: an edge must also beat the public formula

# Baseline
MARKET_MAX_AGE_S = _env("MARKET_MAX_AGE_S", 5.0, float)    # older quotes fall back to the formula
MARKET_MAX_OVERROUND = _env("MARKET_MAX_OVERROUND", 0.10, float)
VOL_LOOKBACK_S = _env("VOL_LOOKBACK_S", 3600, int)         # realized volatility window
MIN_VOL_SAMPLES = _env("MIN_VOL_SAMPLES", 300, int)

# Price oracle
MIN_VENUES = _env("MIN_VENUES", 3, int)                    # median needs 3 of 4 exchanges
ORACLE_POLL_S = 1.0
