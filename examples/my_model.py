"""Template for your own Edge5 miner model.

Run it with:
    python neurons/miner.py --network test --netuid <NETUID> \
        --wallet.name edge5 --wallet.hotkey miner1 --port 8091 \
        --external-ip <YOUR_PUBLIC_IP> --model examples.my_model:predict

The function receives a PredictRequest and returns P(close > open) for the window.
It may be sync or async and must answer within about 1.5 seconds. Your model runs only
on your machine; validators see nothing but the number it returns.
"""
import math
import time

from edge5.protocol import PredictRequest
from edge5.windows import parse_iso

WINDOW_S = 300


def predict(req: PredictRequest) -> float:
    """Example only: a shrunk guess that leans on how much of the window is left.

    Replace this with your own model (order books, funding, cross-exchange lead-lag,
    market odds, anything). Copying the market odds scores zero; only information
    the market does not already price earns weight.
    """
    remaining = parse_iso(req.window_start) + WINDOW_S - time.time()
    elapsed_share = min(1.0, max(0.0, 1.0 - remaining / WINDOW_S))
    return 0.5 + 0.0 * math.tanh(elapsed_share)  # neutral until you add a real signal
