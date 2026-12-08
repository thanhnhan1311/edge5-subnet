"""End-to-end check of the miner endpoint: signed requests from a validator succeed,
unsigned, wrongly bound or non-validator requests are refused."""
import asyncio
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

bt = pytest.importorskip("bittensor")
from fastapi.testclient import TestClient  # noqa: E402

from edge5 import config, windows  # noqa: E402
from edge5.chain import LocalChain  # noqa: E402
from edge5.protocol import PredictRequest  # noqa: E402
from edge5.transport import sign_headers  # noqa: E402
from neurons.miner import ValidatorSet, create_app  # noqa: E402


class FixedModel:
    background = []

    async def predict(self, req):
        return 0.73


def _wallet(path, name):
    w = bt.Wallet(name=name, hotkey="default", path=str(path))
    w.create_new_hotkey(overwrite=True, suppress=True)
    return w


@pytest.fixture()
def setup(tmp_path):
    validator, miner, outsider = (_wallet(tmp_path, n) for n in ("v", "m", "o"))
    neurons = {"owner_uid": 0, "neurons": [
        {"uid": 0, "hotkey": validator.hotkey.ss58_address, "url": None, "validator_permit": True},
        {"uid": 1, "hotkey": miner.hotkey.ss58_address, "url": "http://x", "validator_permit": False},
        {"uid": 2, "hotkey": outsider.hotkey.ss58_address, "url": None, "validator_permit": False},
    ]}
    nf = tmp_path / "neurons.json"
    nf.write_text(json.dumps(neurons))
    chain = LocalChain(str(nf), miner.hotkey.ss58_address)
    vs = ValidatorSet(chain)
    vs.hotkeys = {validator.hotkey.ss58_address}
    app = create_app(FixedModel(), miner.hotkey.ss58_address, vs)
    return TestClient(app), validator, miner, outsider


def _body():
    now = time.time()
    req = PredictRequest(window_start=windows.iso(windows.window_start(now)), checkpoint_s=0,
                         open_price=90000.0, deadline=windows.iso(now + 5))
    return req.model_dump_json().encode()


def test_signed_validator_request_is_answered(setup):
    client, validator, miner, _ = setup
    body = _body()
    r = client.post(config.PREDICT_PATH, content=body,
                    headers=sign_headers(validator, body, miner.hotkey.ss58_address))
    assert r.status_code == 200
    assert r.json() == {"p_up": 0.73}


def test_unsigned_request_is_refused(setup):
    client, *_ = setup
    r = client.post(config.PREDICT_PATH, content=_body())
    assert r.status_code == 401


def test_request_bound_to_another_miner_is_refused(setup):
    client, validator, _, outsider = setup
    body = _body()
    r = client.post(config.PREDICT_PATH, content=body,
                    headers=sign_headers(validator, body, outsider.hotkey.ss58_address))
    assert r.status_code == 401


def test_non_validator_is_refused(setup):
    client, _, miner, outsider = setup
    body = _body()
    r = client.post(config.PREDICT_PATH, content=body,
                    headers=sign_headers(outsider, body, miner.hotkey.ss58_address))
    assert r.status_code == 403


def test_tampered_body_is_refused(setup):
    client, validator, miner, _ = setup
    body = _body()
    headers = sign_headers(validator, body, miner.hotkey.ss58_address)
    r = client.post(config.PREDICT_PATH, content=body.replace(b"90000", b"10000"), headers=headers)
    assert r.status_code == 401
