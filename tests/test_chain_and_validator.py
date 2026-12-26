"""Chain adapter and validator logic against fakes (no network)."""
import asyncio
import json
import math
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

bt = pytest.importorskip("bittensor")

from edge5 import chain as chain_mod  # noqa: E402
from edge5.chain import LocalChain  # noqa: E402
from edge5.scoring import MarketQuote, SkillTracker  # noqa: E402
from edge5.storage import Store  # noqa: E402
from neurons.validator import Validator  # noqa: E402


class FakeClient:
    def __init__(self):
        self.executed = []
        self.subnets = SimpleNamespace(metagraph=self._metagraph)

    async def _metagraph(self, netuid, commitments=True):
        mk = lambda uid, hk, axon, vp: SimpleNamespace(uid=uid, hotkey=hk, axon=axon,  # noqa: E731
                                                       validator_permit=vp)
        return SimpleNamespace(owner_hotkey="5Owner", neurons=[
            mk(0, "5Owner", None, True), mk(1, "5MinerA", "1.2.3.4:8091", False),
            mk(2, "5MinerB", None, False)])

    async def execute(self, intent, wallet):
        self.executed.append(intent)
        return SimpleNamespace(success=True)


class FakeSubtensor:
    client = None

    def __init__(self, network):
        self.network = network

    def __await__(self):
        async def connect():
            FakeSubtensor.client = FakeSubtensor.client or FakeClient()
            return FakeSubtensor.client
        return connect().__await__()


@pytest.fixture()
def fake_bt(monkeypatch):
    calls = []
    FakeSubtensor.client = None
    monkeypatch.setattr(bt, "Subtensor", FakeSubtensor)
    monkeypatch.setattr(bt, "set_weights", lambda netuid, weights, **kw: calls.append((netuid, weights, kw)))
    return calls


def test_bittensor_chain_reads_metagraph_and_serves(fake_bt):
    wallet = SimpleNamespace(hotkey=SimpleNamespace(ss58_address="5Owner"))
    c = chain_mod.BittensorChain("test", 77, wallet)

    async def go():
        neurons = await c.neurons()
        assert [n.url for n in neurons] == [None, "http://1.2.3.4:8091", None]
        assert c.burn_uid(neurons) == 0
        await c.serve("5.6.7.8", 8091)
        await c.set_weights({1: 1.0})

    asyncio.run(go())
    intent = FakeSubtensor.client.executed[0]
    assert (intent.netuid, intent.ip, intent.port) == (77, "5.6.7.8", 8091)
    assert fake_bt == [(77, {1: 1.0}, {"wallet": wallet, "network": "test"})]


class FakeOracle:
    def __init__(self, prices, sigma=1e-4):
        self.prices, self._sigma = prices, sigma

    def price_at(self, ts, tol=2.0):
        return self.prices.get(int(ts))

    def sigma(self, ts):
        return self._sigma


class FakeOdds:
    def __init__(self, quote=None):
        self.quote = quote

    def quote_at(self, ws, at_ts):
        return self.quote


def _validator(tmp_path, oracle, odds):
    nf = tmp_path / "neurons.json"
    nf.write_text(json.dumps({"owner_uid": 0, "neurons": [
        {"uid": 0, "hotkey": "5Val", "url": None, "validator_permit": True},
        {"uid": 1, "hotkey": "5A", "url": "http://a", "validator_permit": False},
        {"uid": 2, "hotkey": "5B", "url": "http://b", "validator_permit": False}]}))
    chain = LocalChain(str(nf), "5Val", str(tmp_path))
    store = Store(str(tmp_path / "db.sqlite"))
    return Validator(chain, None, oracle, odds, store, SkillTracker(half_life=10)), chain


def test_baseline_prefers_market_then_formula_then_none(tmp_path):
    ws = 1_000_200
    oracle = FakeOracle({ws: 100.0, ws + 62: 100.1})
    quote = MarketQuote(p_up=0.66, ts=ws + 61.5, overround=0.01)
    v, _ = _validator(tmp_path, oracle, FakeOdds(quote))
    b, src, f = v.baseline_at(ws, 100.0, ws + 62)
    assert (b, src) == (0.66, "market") and f > 0.5          # the formula is kept alongside
    v.odds = FakeOdds(None)
    b, src, f2 = v.baseline_at(ws, 100.0, ws + 62)
    assert src == "formula" and b > 0.5 and b == f2 == f
    v.oracle = FakeOracle({})
    assert v.baseline_at(ws, 100.0, ws + 62) == (None, None, None)
    v.odds = FakeOdds(quote)                                  # odds but no prices: no formula
    assert v.baseline_at(ws, 100.0, ws + 62) == (0.66, "market", None)


def test_set_weights_burns_then_pays_skill(tmp_path):
    v, chain = _validator(tmp_path, FakeOracle({}), FakeOdds())

    async def go():
        await v.refresh_neurons()
        assert [n.uid for n in v.miners()] == [1, 2]       # never queries itself
        await v.set_weights()
        assert chain.history[-1] == {0: 1.0}               # nobody eligible yet: burn
        for _ in range(1200):
            v.tracker.update("5A", 0.01)
            v.tracker.update("5B", -0.01)
        await v.set_weights()
        assert chain.history[-1] == {1: 1.0}
        assert v.weights == {1: 1.0}

    asyncio.run(go())


def test_rebuild_tracker_replays_stored_scores(tmp_path):
    from neurons.validator import rebuild_tracker
    from edge5.scoring import improvement
    store = Store(str(tmp_path / "r.sqlite"))
    live = SkillTracker(half_life=10)
    for k in range(20):
        ws = 1_000_000 + 300 * k
        y = k % 2
        rows = []
        for c, b in ((0, 0.5), (60, 0.6)):
            store.add_checkpoint(ws, c, b, "market", b)
            preds = [(1, "5A", 0.7, True), (2, "5B", 0.3, True)]
            store.add_predictions(ws, c, preds)
            rows.append((b, preds))
        store.add_window(ws, 100.0, 101.0 if y else 99.0, y, False)
        for b, preds in rows:
            for _uid, hk, p, _ok in preds:
                live.update(hk, improvement(p, b, y))
    store.add_window(2_000_000, 100.0, 100.0, None, True)      # voided windows are skipped
    rebuilt = SkillTracker(half_life=10)
    assert rebuild_tracker(rebuilt, store) == 80
    for hk in ("5A", "5B"):
        assert all(math.isclose(a, b, rel_tol=1e-12) for a, b in zip(rebuilt.stats(hk), live.stats(hk)))


def test_rebuild_formula_tracker_uses_only_known_formula(tmp_path):
    from neurons.validator import rebuild_tracker
    from edge5.scoring import improvement
    store = Store(str(tmp_path / "f.sqlite"))
    ws = 1_000_000
    store.add_checkpoint(ws, 0, 0.5, "formula", 0.5)              # old row: formula is the baseline
    store.add_checkpoint(ws, 60, 0.6, "market", 0.6)              # old row: formula unknown
    store.add_checkpoint(ws, 120, 0.7, "market", 0.7, 0.8)        # new row: formula stored
    for c in (0, 60, 120):
        store.add_predictions(ws, c, [(1, "5A", 0.9, True)])
    store.add_window(ws, 100.0, 101.0, 1, False)
    main, formula = SkillTracker(half_life=10**9), SkillTracker(half_life=10**9)
    assert rebuild_tracker(main, store, formula) == 3
    assert main.stats("5A")[2] == 3 and formula.stats("5A")[2] == 2
    expect = (improvement(0.9, 0.5, 1) + improvement(0.9, 0.8, 1)) / 2
    assert math.isclose(formula.stats("5A")[0], expect, rel_tol=1e-9)


def test_formula_copier_is_not_paid_when_formula_beats_market(tmp_path):
    """The live testnet case from 14 December on: the public formula beats the market odds.
    A formula copier must not take the emission; a miner that beats both is paid."""
    v, chain = _validator(tmp_path, FakeOracle({}), FakeOdds())
    v.formula_tracker = SkillTracker(half_life=10)

    async def go():
        await v.refresh_neurons()
        for _ in range(1200):
            v.tracker.update("5A", 0.012)            # copies the formula: beats the market...
            v.formula_tracker.update("5A", 0.0)      # ...but has nothing over the formula
            v.tracker.update("5B", -0.001)           # copies the market
            v.formula_tracker.update("5B", -0.013)
        await v.set_weights()
        assert chain.history[-1] == {0: 1.0}         # nobody beats both: burn
        for _ in range(1200):
            v.tracker.update("5B", 0.02)
            v.formula_tracker.update("5B", 0.008)
        await v.set_weights()
        assert chain.history[-1] == {2: 1.0}
        row = {r["uid"]: r for r in v.store.latest_skills()}[2]
        assert row["skill_vs_formula"] > 0 and row["edge"] > 0

    asyncio.run(go())
