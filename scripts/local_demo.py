#!/usr/bin/env python3
"""Run a full Edge5 network on one machine, with no chain and no internet.

Starts one validator and four miners as separate processes, talking signed HTTP on
localhost, on a synthetic BTC price with 30-second windows:

  uid 1  market   copies the market odds        -> skill near zero
  uid 2  formula  volatility formula only       -> below zero (the market knows more)
  uid 3  random   uniform guesses               -> far below zero
  uid 4  skilled  market + a noisy hint of the future (demo only) -> above zero, paid

uid 0 is the validator and the subnet owner, so it is the burn uid.
Open http://127.0.0.1:8090 while it runs to watch the dashboard.

  python scripts/local_demo.py --minutes 12
"""
from __future__ import annotations

import argparse
import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEMO_ENV = {
    "EDGE5_WINDOW_S": "30",
    "EDGE5_CHECKPOINTS_S": "0,6,12,18,24",
    "EDGE5_DEADLINE_S": "2",
    "EDGE5_MIN_SCORED": "25",
    "EDGE5_HALF_LIFE": "60",
    "EDGE5_WEIGHTS_EVERY_S": "30",
}
MINERS = [("market", 9101), ("formula", 9102), ("random", 9103), ("skilled", 9104)]


def make_wallet(path: str, name: str):
    import bittensor as bt
    w = bt.Wallet(name=name, hotkey="default", path=path)
    w.create_new_hotkey(overwrite=True, suppress=True)
    return w.hotkey.ss58_address


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=12.0)
    ap.add_argument("--feed-port", type=int, default=8090)
    ap.add_argument("--seed", type=int, default=random.randint(1, 10**6))
    args = ap.parse_args()

    work = tempfile.mkdtemp(prefix="edge5-demo-")
    wallets = os.path.join(work, "wallets")
    neurons = [{"uid": 0, "hotkey": make_wallet(wallets, "validator"), "url": None,
                "validator_permit": True}]
    for i, (model, port) in enumerate(MINERS, start=1):
        neurons.append({"uid": i, "hotkey": make_wallet(wallets, f"miner_{model}"),
                        "url": f"http://127.0.0.1:{port}", "validator_permit": False})
    neurons_file = os.path.join(work, "neurons.json")
    with open(neurons_file, "w") as f:
        json.dump({"owner_uid": 0, "neurons": neurons}, f, indent=1)

    start = int(time.time()) - 3600
    env = {**os.environ, **DEMO_ENV}
    common = ["--local-neurons", neurons_file, "--synthetic-seed", str(args.seed),
              "--synthetic-start", str(start), "--wallet.path", wallets]
    procs = []
    for model, port in MINERS:
        procs.append(subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "neurons", "miner.py"), "--model", model,
             "--port", str(port), "--wallet.name", f"miner_{model}", *common],
            env=env, stdout=open(os.path.join(work, f"miner_{model}.log"), "w"),
            stderr=subprocess.STDOUT))
    state = os.path.join(work, "state")
    procs.append(subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "neurons", "validator.py"), "--wallet.name", "validator",
         "--state-dir", state, "--feed-port", str(args.feed_port), *common],
        env=env, stdout=open(os.path.join(work, "validator.log"), "w"), stderr=subprocess.STDOUT))

    print(f"Edge5 local demo running in {work}")
    print(f"Dashboard: http://127.0.0.1:{args.feed_port}   (Ctrl+C to stop early)")
    try:
        time.sleep(args.minutes * 60)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.send_signal(signal.SIGINT)
        time.sleep(1)
        for p in procs:
            p.kill()

    names = {0: "validator (burn)", **{i: m for i, (m, _) in enumerate(MINERS, start=1)}}
    db = os.path.join(state, "edge5.sqlite")
    rows = []
    if os.path.exists(db):
        con = sqlite3.connect(db)
        rows = con.execute("SELECT uid, ema, skill_formula, edge, n, weight FROM skills "
                           "WHERE ts=(SELECT MAX(ts) FROM skills) ORDER BY ema DESC").fetchall()
        windows = con.execute("SELECT COUNT(*), SUM(voided) FROM windows").fetchone()
        print(f"\nWindows closed: {windows[0]} (voided: {windows[1] or 0})")
    print(f"{'uid':>3}  {'miner':<10} {'vs market':>10} {'vs formula':>10} {'edge':>10} "
          f"{'scored':>7} {'weight':>7}")
    num = lambda x: f"{x:>10.5f}" if x is not None else f"{'':>10}"   # noqa: E731
    for uid, ema, sf, edge, n, w in rows:
        print(f"{uid:>3}  {names.get(uid, '?'):<10} {ema:>10.5f} {num(sf)} {num(edge)} {n:>7} {w:>7.3f}")
    wpath = os.path.join(state, "weights.json")
    if os.path.exists(wpath):
        print("Last weights set:", open(wpath).read().replace("\n", " "))
    print(f"Logs: {work}")


if __name__ == "__main__":
    main()
