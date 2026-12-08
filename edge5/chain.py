"""Chain access for Edge5 neurons, on top of the Bittensor v11 SDK.

The v11 SDK talks to the chain only (wallets, metagraph, weights, serving). Miner and
validator networking is plain HTTP signed with btauth/1 (see transport.py).

Every method here is async. Reads and serving use one long-lived async client
(`await bt.Subtensor(network)`); weights go through `bt.set_weights`, which conforms
them to the subnet's hyperparameters and picks plaintext or commit-reveal itself.

LocalChain replaces the chain for the local demo and tests: neurons come from a JSON
file and weights are written to disk instead of the chain.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger("edge5.chain")

DEFAULT_WALLET_PATH = os.path.expanduser("~/.bittensor/wallets")


@dataclass
class Neuron:
    uid: int
    hotkey: str
    url: Optional[str]          # http://ip:port when the neuron serves an axon
    validator_permit: bool


def load_wallet(name: str, hotkey: str, path: Optional[str] = None):
    import bittensor as bt
    return bt.Wallet(name=name, hotkey=hotkey, path=path or DEFAULT_WALLET_PATH)


class BittensorChain:
    def __init__(self, network: str, netuid: int, wallet):
        import bittensor as bt
        self.bt = bt
        self.network = network
        self.netuid = netuid
        self.wallet = wallet
        self.owner_hotkey: Optional[str] = None
        self._client = None
        self._lock = asyncio.Lock()

    @property
    def hotkey_ss58(self) -> str:
        return self.wallet.hotkey.ss58_address

    async def _get_client(self):
        async with self._lock:
            if self._client is None:
                self._client = await self.bt.Subtensor(self.network)
            return self._client

    async def neurons(self) -> list[Neuron]:
        client = await self._get_client()
        mg = await client.subnets.metagraph(self.netuid, commitments=False)
        if mg is None:
            raise RuntimeError(f"subnet {self.netuid} does not exist on {self.network}")
        self.owner_hotkey = mg.owner_hotkey
        return [Neuron(uid=n.uid, hotkey=n.hotkey,
                       url=f"http://{n.axon}" if n.axon else None,
                       validator_permit=bool(n.validator_permit))
                for n in mg.neurons]

    def burn_uid(self, neurons: list[Neuron]) -> int:
        """The subnet owner's uid when registered, else uid 0."""
        for n in neurons:
            if self.owner_hotkey and n.hotkey == self.owner_hotkey:
                return n.uid
        return 0

    async def set_weights(self, weights: dict[int, float]) -> None:
        # bt.set_weights is blocking and keeps its own shared connection.
        await asyncio.to_thread(self.bt.set_weights, self.netuid, weights,
                                wallet=self.wallet, network=self.network)

    async def serve(self, ip: str, port: int) -> None:
        client = await self._get_client()
        res = await client.execute(self.bt.ServeAxon(netuid=self.netuid, ip=ip, port=port),
                                   self.wallet)
        if not getattr(res, "success", False):
            raise RuntimeError(f"serve axon failed: {getattr(res, 'error', res)}")


class LocalChain:
    """Neurons from a JSON file; weights written to <state_dir>/weights.json."""

    def __init__(self, neurons_file: str, hotkey_ss58: str, state_dir: str = "."):
        self.neurons_file = neurons_file
        self._hotkey = hotkey_ss58
        self.state_dir = state_dir
        self.history: list[dict[int, float]] = []

    @property
    def hotkey_ss58(self) -> str:
        return self._hotkey

    def _read(self) -> dict:
        with open(self.neurons_file) as f:
            return json.load(f)

    async def neurons(self) -> list[Neuron]:
        return [Neuron(**n) for n in self._read()["neurons"]]

    def burn_uid(self, neurons: list[Neuron]) -> int:
        return int(self._read().get("owner_uid", 0))

    async def set_weights(self, weights: dict[int, float]) -> None:
        self.history.append(weights)
        with open(os.path.join(self.state_dir, "weights.json"), "w") as f:
            json.dump({str(k): v for k, v in weights.items()}, f, indent=1)
        log.info("local weights set: %s", {k: round(v, 4) for k, v in weights.items()})

    async def serve(self, ip: str, port: int) -> None:
        log.info("local chain: not serving on chain (%s:%d)", ip, port)
