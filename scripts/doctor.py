#!/usr/bin/env python3
"""Check that a machine is ready to run an Edge5 validator or miner.

  python scripts/doctor.py --network test --netuid <NETUID> \
      --wallet.name edge5 --wallet.hotkey validator

Checks: the four exchange tickers, the Binance Prediction odds API, the wallet's
hotkey, the chain connection, and this hotkey's registration on the subnet.
Each line prints OK or FAIL with the reason; nothing is sent to the chain.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edge5.chain import BittensorChain, load_wallet  # noqa: E402
from edge5.odds import BINANCE_PREDICTION_URL, EVENT_SLUG, parse_binance_event  # noqa: E402
from edge5.oracle import VENUES  # noqa: E402


def line(ok: bool, what: str, detail: str = "") -> bool:
    print(f"[{'OK  ' if ok else 'FAIL'}] {what}{(' - ' + detail) if detail else ''}")
    return ok


async def check_prices() -> int:
    good = 0
    async with httpx.AsyncClient(timeout=3) as c:
        for name, fetch in VENUES.items():
            try:
                px = await fetch(c)
                good += line(True, f"price {name}", f"{px:,.2f}")
            except Exception as e:
                line(False, f"price {name}", type(e).__name__)
    line(good >= 3, "price oracle needs at least 3 of 4 exchanges", f"{good}/4 reachable")
    return good


async def check_odds() -> bool:
    try:
        async with httpx.AsyncClient(timeout=4, headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.post(BINANCE_PREDICTION_URL, json={"eventSlug": EVENT_SLUG})
            parsed = parse_binance_event(r.json()["data"])
        return line(parsed is not None, "Binance Prediction odds",
                    f"round {parsed[0]} up={parsed[1]} down={parsed[2]}" if parsed else "unparseable")
    except Exception as e:
        return line(False, "Binance Prediction odds",
                    f"{type(e).__name__} (blocked region? the validator then uses --odds none)")


async def check_chain(args) -> None:
    try:
        wallet = load_wallet(args.wallet_name, args.wallet_hotkey, args.wallet_path)
        hk = wallet.hotkey.ss58_address
        line(True, "wallet hotkey", hk)
    except Exception as e:
        line(False, "wallet hotkey", str(e))
        return
    if args.netuid is None:
        line(False, "chain checks skipped", "pass --netuid")
        return
    try:
        chain = BittensorChain(args.network, args.netuid, wallet)
        neurons = await chain.neurons()
        line(True, f"subnet {args.netuid} on {args.network}", f"{len(neurons)} neurons")
    except Exception as e:
        line(False, f"subnet {args.netuid} on {args.network}", str(e))
        return
    me = next((n for n in neurons if n.hotkey == hk), None)
    if not line(me is not None, "hotkey registered", f"uid {me.uid}" if me else "not registered"):
        return
    line(True, "validator permit", "yes" if me.validator_permit else "no (fine for a miner)")
    line(True, "axon on chain", me.url or "none (fine for a validator)")
    line(True, "burn uid", str(chain.burn_uid(neurons)))


async def main(args) -> None:
    await check_prices()
    await check_odds()
    await check_chain(args)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", default="test")
    ap.add_argument("--netuid", type=int)
    ap.add_argument("--wallet.name", dest="wallet_name", default="default")
    ap.add_argument("--wallet.hotkey", dest="wallet_hotkey", default="default")
    ap.add_argument("--wallet.path", dest="wallet_path", default=None)
    asyncio.run(main(ap.parse_args()))
