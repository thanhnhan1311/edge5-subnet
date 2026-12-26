#!/usr/bin/env python3
"""Edge5 validator.

Every 5-minute UTC window it queries all miners at 5 checkpoints, records the market
baseline and the public formula at each deadline, scores every answer against both when
the window closes, keeps a skill EMA per hotkey and reference, sets weights hourly and
serves the ensemble feed and dashboard.

Testnet:
  python neurons/validator.py --network test --netuid <NETUID> \
      --wallet.name my_validator --wallet.hotkey default --feed-port 8090
Local demo (no chain): see scripts/local_demo.py
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edge5 import config, windows  # noqa: E402
from edge5.chain import BittensorChain, LocalChain, load_wallet  # noqa: E402
from edge5.odds import BinancePredictionOdds, NullOdds, SyntheticOdds  # noqa: E402
from edge5.oracle import PriceOracle, SyntheticOracle, SyntheticPricePath  # noqa: E402
from edge5.protocol import PredictRequest, clip_p  # noqa: E402
from edge5.scoring import (SkillTracker, choose_baseline, combined_edge,  # noqa: E402
                           compute_weights, ensemble, formula_baseline, improvement)
from edge5.storage import Store  # noqa: E402
from edge5.transport import query_miner  # noqa: E402

log = logging.getLogger("edge5.validator")


async def sleep_until(ts: float) -> None:
    delay = ts - time.time()
    if delay > 0:
        await asyncio.sleep(delay)


def rebuild_tracker(tracker: SkillTracker, store: Store,
                    formula_tracker: SkillTracker | None = None) -> int:
    """Re-score every stored prediction, e.g. after the tracker gains a new statistic.

    The formula tracker only sees predictions whose checkpoint recorded the formula."""
    tracker.reset()
    if formula_tracker is not None:
        formula_tracker.reset()
    count = 0
    for hk, p, b, f, y in store.scored_history():
        tracker.update(hk, improvement(p, b, y))
        if formula_tracker is not None and f is not None:
            formula_tracker.update(hk, improvement(p, f, y))
        count += 1
    tracker.save()
    if formula_tracker is not None:
        formula_tracker.save()
    log.info("rebuilt skill tracker from %d stored predictions", count)
    return count


class Validator:
    def __init__(self, chain, wallet, oracle, odds, store: Store, tracker: SkillTracker,
                 burn_uid: int | None = None, formula_tracker: SkillTracker | None = None):
        self.chain, self.wallet, self.oracle, self.odds = chain, wallet, oracle, odds
        self.burn_override = burn_uid
        self.store, self.tracker = store, tracker
        self.formula_tracker = formula_tracker    # None: pay edge over the market alone
        self.neurons = []
        self.burn = 0
        self.weights: dict[int, float] = {}
        self.http = httpx.AsyncClient(limits=httpx.Limits(max_connections=512))
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro, name: str) -> None:
        """Keep a reference to background tasks and log any crash instead of losing it."""
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.error("task %s crashed", t.get_name(), exc_info=t.exception())

        task.add_done_callback(done)

    # ---- chain state -------------------------------------------------------------
    async def refresh_neurons(self) -> None:
        try:
            self.neurons = await self.chain.neurons()
            self.burn = (self.burn_override if self.burn_override is not None
                         else self.chain.burn_uid(self.neurons))
            for t in self.trackers():
                t.forget_missing(n.hotkey for n in self.neurons)
        except Exception as e:
            log.warning("metagraph refresh failed, keeping %d neurons: %s", len(self.neurons), e)

    def trackers(self) -> list[SkillTracker]:
        return [self.tracker] + self.guards()

    def guards(self) -> list[SkillTracker]:
        return [self.formula_tracker] if self.formula_tracker is not None else []

    def miners(self):
        me = self.chain.hotkey_ss58
        return [n for n in self.neurons if n.url and n.hotkey != me]

    async def set_weights(self) -> None:
        uid_hotkeys = {n.uid: n.hotkey for n in self.neurons if n.hotkey != self.chain.hotkey_ss58}
        weights = compute_weights(uid_hotkeys, self.tracker, self.burn, guards=self.guards())
        self.weights = {u: w for u, w in weights.items() if u != self.burn}
        rows = []
        for uid, hk in uid_hotkeys.items():
            mean, _se, n = self.tracker.stats(hk)       # bias-corrected skill
            f_mean = None
            if self.formula_tracker is not None:
                fm, _fse, fn = self.formula_tracker.stats(hk)
                f_mean = fm if fn else None
            rows.append((uid, hk, mean if n else 0.0, n, weights.get(uid, 0.0),
                         combined_edge(hk, self.tracker, self.guards()), f_mean))
        self.store.add_skills(rows)
        try:
            await self.chain.set_weights(weights)
            log.info("weights set: %s", {u: round(w, 4) for u, w in weights.items()})
        except Exception as e:
            log.warning("set_weights failed (will retry next round): %s", e)

    async def weights_loop(self) -> None:
        await asyncio.sleep(10)
        while True:
            await self.set_weights()
            await asyncio.sleep(config.WEIGHTS_EVERY_S)

    # ---- one window ----------------------------------------------------------------
    def baseline_at(self, ws: int, open_px: float, at_ts: float):
        """(b, source, formula) at at_ts; (None, None, None) when neither odds nor prices
        are usable. formula is the public fair value, or None without prices."""
        s_now, sigma = self.oracle.price_at(at_ts), self.oracle.sigma(at_ts)
        quote = self.odds.quote_at(ws, at_ts)
        if s_now is not None and sigma is not None:
            f_b = formula_baseline(s_now, open_px, sigma, ws + config.WINDOW_S - at_ts)
        elif quote is None:
            return None, None, None
        else:
            f_b = None
        b, src = choose_baseline(quote, at_ts, f_b if f_b is not None else 0.5)
        if src == "formula" and f_b is None:
            return None, None, None
        return b, src, (clip_p(f_b) if f_b is not None else None)

    async def run_window(self, ws: int) -> None:
        await sleep_until(ws + 0.3)
        open_px = self.oracle.price_at(ws)
        if open_px is None:
            log.warning("window %s skipped: no opening price", windows.iso(ws))
            return
        scored: list[tuple[float, float | None, list]] = []   # (baseline, formula, rows) per checkpoint
        for c, t_c in windows.checkpoint_times(ws):
            await sleep_until(t_c)
            miners = self.miners()
            dl = windows.deadline(ws, c)
            req = PredictRequest(window_start=windows.iso(ws), checkpoint_s=c, open_price=open_px,
                                 deadline=windows.iso(dl))
            answers = await asyncio.gather(*(query_miner(self.http, self.wallet, n.hotkey, n.url,
                                                          req, dl) for n in miners))
            rows = []
            for n, (p, _) in zip(miners, answers):
                ok = p is not None
                rows.append((n.uid, n.hotkey, clip_p(p) if ok else config.MISSING_P, ok))
            await sleep_until(dl + 0.3)
            b, src, f_b = self.baseline_at(ws, open_px, dl)
            if b is None:
                log.warning("checkpoint %s+%ds unscored: no baseline", windows.iso(ws), c)
                continue
            ens = ensemble({uid: p for uid, _, p, ok in rows if ok}, self.weights, b)
            self.store.add_predictions(ws, c, rows)
            self.store.add_checkpoint(ws, c, b, src, ens, f_b)
            scored.append((b, f_b, rows))
            log.info("%s +%3ds  miners=%d answered=%d  baseline=%.3f (%s)  ensemble=%.3f",
                     windows.iso(ws), c, len(rows), sum(r[3] for r in rows), b, src, ens)

        await sleep_until(ws + config.WINDOW_S + 1.0)
        close_px = self.oracle.price_at(ws + config.WINDOW_S)
        if close_px is None or close_px == open_px:
            self.store.add_window(ws, open_px, close_px, None, True)
            log.info("window %s voided (close=%s)", windows.iso(ws), close_px)
            return
        y = int(close_px > open_px)
        for b, f_b, rows in scored:
            for _uid, hk, p, _ok in rows:
                self.tracker.update(hk, improvement(p, b, y))
                if self.formula_tracker is not None and f_b is not None:
                    self.formula_tracker.update(hk, improvement(p, f_b, y))
        for t in self.trackers():
            t.save()
        self.store.add_window(ws, open_px, close_px, y, False)
        log.info("window %s closed %s (%.2f -> %.2f)", windows.iso(ws), "UP" if y else "DOWN",
                 open_px, close_px)

    async def run(self) -> None:
        await self.refresh_neurons()
        self._spawn(self.weights_loop(), "weights")
        ws = windows.next_window_start(time.time())
        log.info("validator %s starting; first window %s", self.chain.hotkey_ss58, windows.iso(ws))
        while True:
            await sleep_until(ws - min(5, config.WINDOW_S / 6))
            await self.refresh_neurons()
            self._spawn(self.run_window(ws), f"window-{ws}")
            ws += config.WINDOW_S


async def serve_feed(store: Store, port: int, live_keys: set[str]) -> None:
    import uvicorn
    from edge5.feed import create_app
    server = uvicorn.Server(uvicorn.Config(create_app(store, live_keys), host="0.0.0.0", port=port,
                                           log_level="warning"))
    await server.serve()


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Edge5 validator")
    ap.add_argument("--network", default="test", help="finney | test | local | ws://...")
    ap.add_argument("--netuid", type=int)
    ap.add_argument("--wallet.name", dest="wallet_name", default="default")
    ap.add_argument("--wallet.hotkey", dest="wallet_hotkey", default="default")
    ap.add_argument("--wallet.path", dest="wallet_path", default=None)
    ap.add_argument("--odds", choices=["binance", "none"], default="binance",
                    help="market odds source for the baseline")
    ap.add_argument("--venues", default="binance,coinbase,okx,kraken")
    ap.add_argument("--state-dir", default="./state")
    ap.add_argument("--burn-uid", type=int, default=None,
                    help="uid that receives weight when no miner beats the market and the formula "
                         "(default: the subnet owner's uid)")
    ap.add_argument("--feed-port", type=int, default=8090, help="0 disables the feed server")
    ap.add_argument("--feed-keys", default=os.environ.get("EDGE5_FEED_KEYS", ""),
                    help="comma-separated API keys that get the live feed")
    # local demo
    ap.add_argument("--local-neurons", help="JSON neuron list; runs without a chain")
    ap.add_argument("--synthetic-seed", type=int)
    ap.add_argument("--synthetic-start", type=int)
    return ap.parse_args(argv)


async def amain(args) -> None:
    os.makedirs(args.state_dir, exist_ok=True)
    wallet = load_wallet(args.wallet_name, args.wallet_hotkey, args.wallet_path)
    if args.local_neurons:
        chain = LocalChain(args.local_neurons, wallet.hotkey.ss58_address, args.state_dir)
    else:
        if args.netuid is None:
            sys.exit("--netuid is required on a real network")
        chain = BittensorChain(args.network, args.netuid, wallet)
    if args.synthetic_seed is not None:
        path = SyntheticPricePath(args.synthetic_seed, args.synthetic_start)
        oracle, odds = SyntheticOracle(path), SyntheticOdds(path, config.WINDOW_S)
    else:
        oracle = PriceOracle(args.venues.split(","))
        odds = BinancePredictionOdds() if args.odds == "binance" else NullOdds()
    store = Store(os.path.join(args.state_dir, "edge5.sqlite"))
    tracker = SkillTracker(os.path.join(args.state_dir, "skills.json"))
    formula_tracker = None
    if config.FORMULA_GUARD:
        f_path = os.path.join(args.state_dir, "skills_formula.json")
        fresh = not os.path.exists(f_path)
        formula_tracker = SkillTracker(f_path)
        if fresh or formula_tracker.needs_rebuild:
            rebuild_tracker(tracker, store, formula_tracker)
    if tracker.needs_rebuild:
        rebuild_tracker(tracker, store, formula_tracker)
    v = Validator(chain, wallet, oracle, odds, store, tracker, burn_uid=args.burn_uid,
                  formula_tracker=formula_tracker)
    tasks = [oracle.run(), odds.run(), v.run()]
    if args.feed_port:
        keys = {k.strip() for k in args.feed_keys.split(",") if k.strip()}
        tasks.append(serve_feed(store, args.feed_port, keys))
    await asyncio.gather(*tasks)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(amain(parse_args()))


if __name__ == "__main__":
    main()
