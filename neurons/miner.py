#!/usr/bin/env python3
"""Edge5 miner.

Serves POST /predict. Each request must be signed (btauth/1) by a hotkey with a
validator permit on the subnet and bound to this miner's hotkey. The answer comes
from the chosen model; see edge5/models.py.

Testnet (reference miner that returns the market baseline):
  python neurons/miner.py --network test --netuid <NETUID> \
      --wallet.name my_miner --wallet.hotkey default --port 8091 --model market
Your own private model:
  python neurons/miner.py ... --model my_strategy:predict
Behind NAT (home router, WSL): forward a public TCP port to --port, for example with a
TCP tunnel, and publish the tunnel's address with --external-ip and --external-port.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from edge5 import config  # noqa: E402
from edge5.chain import BittensorChain, LocalChain, load_wallet  # noqa: E402
from edge5.models import build_model, run_background  # noqa: E402
from edge5.oracle import SyntheticPricePath  # noqa: E402
from edge5.protocol import PredictRequest, clip_p  # noqa: E402
from edge5.transport import verify_request  # noqa: E402
from edge5.windows import parse_iso  # noqa: E402

log = logging.getLogger("edge5.miner")


class ValidatorSet:
    """Hotkeys allowed to query this miner: validator permits, refreshed every 5 minutes."""

    def __init__(self, chain, allow_any: bool = False, refresh_s: int = 300):
        self.chain, self.allow_any, self.refresh_s = chain, allow_any, refresh_s
        self.hotkeys: set[str] = set()

    def allowed(self, hotkey: str) -> bool:
        return self.allow_any or hotkey in self.hotkeys

    async def run(self) -> None:
        while True:
            try:
                neurons = await self.chain.neurons()
                self.hotkeys = {n.hotkey for n in neurons if n.validator_permit}
            except Exception as e:
                log.warning("validator set refresh failed: %s", e)
            await asyncio.sleep(self.refresh_s)


def create_app(model, hotkey_ss58: str, validators: ValidatorSet) -> FastAPI:
    import bittensor as bt
    app = FastAPI(title="Edge5 miner")

    @app.post(config.PREDICT_PATH)
    async def predict(request: Request):
        body = await request.body()
        try:
            caller = verify_request(request.headers, body, hotkey_ss58)
        except bt.http_auth.AuthError as e:
            return JSONResponse({"error": str(e)}, status_code=401)
        if not validators.allowed(caller.hotkey_ss58):
            return JSONResponse({"error": "caller has no validator permit"}, status_code=403)
        try:
            req = PredictRequest.model_validate_json(body)
        except Exception:
            return JSONResponse({"error": "bad request"}, status_code=400)
        if time.time() > parse_iso(req.deadline):
            return JSONResponse({"error": "past deadline"}, status_code=408)
        try:
            p = await asyncio.wait_for(model.predict(req), timeout=max(0.1, config.DEADLINE_S - 0.3))
        except Exception as e:
            log.warning("model failed: %s", e)
            p = 0.5
        return {"p_up": clip_p(p)}

    @app.get("/health")
    async def health():
        return {"ok": True, "hotkey": hotkey_ss58}

    return app


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Edge5 miner")
    ap.add_argument("--network", default="test")
    ap.add_argument("--netuid", type=int)
    ap.add_argument("--wallet.name", dest="wallet_name", default="default")
    ap.add_argument("--wallet.hotkey", dest="wallet_hotkey", default="default")
    ap.add_argument("--wallet.path", dest="wallet_path", default=None)
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--external-ip", help="public IP to publish on chain (required on testnet)")
    ap.add_argument("--external-port", type=int, default=None,
                    help="public port to publish on chain when it differs from --port "
                         "(NAT port forward or TCP tunnel); default: --port")
    ap.add_argument("--no-serve", action="store_true", help="do not publish the axon on chain")
    ap.add_argument("--model", default="market",
                    help="market | formula | random | module.path:function")
    # local demo
    ap.add_argument("--local-neurons")
    ap.add_argument("--synthetic-seed", type=int)
    ap.add_argument("--synthetic-start", type=int)
    return ap.parse_args(argv)


async def amain(args) -> None:
    import uvicorn
    wallet = load_wallet(args.wallet_name, args.wallet_hotkey, args.wallet_path)
    hotkey = wallet.hotkey.ss58_address
    if args.local_neurons:
        chain = LocalChain(args.local_neurons, hotkey)
        validators = ValidatorSet(chain, allow_any=False, refresh_s=5)
    else:
        if args.netuid is None:
            sys.exit("--netuid is required on a real network")
        chain = BittensorChain(args.network, args.netuid, wallet)
        validators = ValidatorSet(chain)
        if not args.no_serve:
            if not args.external_ip:
                sys.exit("--external-ip is required to publish the axon (or pass --no-serve)")
            ext_port = args.external_port or args.port
            await chain.serve(args.external_ip, ext_port)
            log.info("axon published on chain: %s:%d (listening on :%d)",
                     args.external_ip, ext_port, args.port)
    path = None
    if args.synthetic_seed is not None:
        path = SyntheticPricePath(args.synthetic_seed, args.synthetic_start)
    model = build_model(args.model, path)
    app = create_app(model, hotkey, validators)
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=args.port, log_level="warning"))
    log.info("miner %s (%s) listening on :%d", hotkey, args.model, args.port)
    await asyncio.gather(server.serve(), validators.run(), run_background(model))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(amain(parse_args()))


if __name__ == "__main__":
    main()
