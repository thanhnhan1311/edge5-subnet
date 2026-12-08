"""Signed HTTP between validators and miners (Bittensor btauth/1).

Validators sign each request with their hotkey and bind it to the miner's hotkey;
miners verify the signature, freshness and receiver before answering.
"""
from __future__ import annotations

import time
from typing import Optional

import httpx

from . import config
from .protocol import PredictRequest, PredictResponse


def sign_headers(wallet, body: bytes, receiver_ss58: str) -> dict[str, str]:
    import bittensor as bt
    headers = bt.http_auth.sign(wallet, method="POST", path=config.PREDICT_PATH, body=body,
                                receiver_ss58=receiver_ss58)
    headers["Content-Type"] = "application/json"
    return headers


async def query_miner(client: httpx.AsyncClient, wallet, miner_hotkey: str, url: str,
                      req: PredictRequest, deadline_ts: float) -> tuple[Optional[float], Optional[float]]:
    """POST the request; returns (p_up, received_at) or (None, None) on any failure
    or when the answer arrives after the deadline."""
    timeout = deadline_ts - time.time()
    if timeout <= 0:
        return None, None
    body = req.model_dump_json().encode()
    try:
        r = await client.post(url.rstrip("/") + config.PREDICT_PATH, content=body,
                              headers=sign_headers(wallet, body, miner_hotkey), timeout=timeout)
        received = time.time()
        if r.status_code != 200 or received > deadline_ts:
            return None, None
        return PredictResponse.model_validate_json(r.content).p_up, received
    except Exception:
        return None, None


def verify_request(headers, body: bytes, self_hotkey_ss58: str, crypto_type: Optional[int] = None):
    """Raise bittensor.http_auth.AuthError unless the request is signed for us; return
    the caller (with .hotkey_ss58)."""
    import bittensor as bt
    return bt.http_auth.verify(headers, body, method="POST", path=config.PREDICT_PATH,
                               self_hotkey_ss58=self_hotkey_ss58,
                               expected_crypto_type=crypto_type or bt.CRYPTO_SR25519,
                               max_age=10.0)
