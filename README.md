# Edge5

**A Bittensor subnet for calibrated 5-minute BTC Up/Down probabilities.**

Miners publish the probability that Bitcoin closes each 5-minute UTC window above its
opening price, five times per window. Validators score every answer against the
market's own live odds, so copying the market or guessing earns nothing. Only real
forecasting edge receives emissions. The subnet's product is a live, skill-weighted
fair-probability feed for the 5-to-15-minute crypto contracts that now dominate
prediction-market volume.

Built for the 2026 Bittensor Global Hackathon, Track 1: Build a Subnet.
Proposal: [docs/Edge5-proposal.pdf](docs/Edge5-proposal.pdf).

**Live on Bittensor testnet as netuid 689**: one validator and three reference miners
(market copier, volatility formula, random) running since December 2026.

![Architecture](docs/architecture.png)

## Why this subnet

- Polymarket's 5-minute BTC contracts passed about $4 billion in cumulative volume
  between their February 12, 2026 launch and July 2026
  ([Crypto Briefing](https://cryptobriefing.com/polymarket-bitcoin-contracts-price-manipulation/)).
- 5-to-15-minute contracts are more than half of crypto trading on Polymarket and Kalshi,
  about $70 million a day combined
  ([crypto.news](https://crypto.news/on-polymarket-and-kalshi-five-minute-crypto-bets-now-dominate-prediction-flows/)).
- Existing forecasting subnets forecast price levels (Precog, SN55) or price paths
  (Synth, SN50). Edge5 forecasts the exact quantity these contracts settle on, and pays
  only for beating the market.

## How it works

| Step | What happens |
| --- | --- |
| Windows | UTC-aligned 5-minute windows, 288 a day |
| Checkpoints | At 0, 60, 120, 180 and 240 s after open, the validator POSTs a signed request to every miner |
| Answer | `{"p_up": 0.64}` within 2 seconds; late, missing or malformed answers count as 0.5; values clipped to [0.01, 0.99] |
| Baseline | Market-implied P(up) at the deadline from Binance Prediction's 5-minute market; falls back to a volatility fair value `Φ(ln(S_t/S_open) / (σ·√(T−t)))` when the quote is stale (>5 s) or its Up and Down prices sit more than 10 cents from summing to 1 |
| Ground truth | Median BTC spot across Binance, Coinbase, OKX and Kraken (needs 3 of 4); flat windows are voided |
| Score | `s = (b − y)² − (p − y)²`, the Brier improvement over the baseline, and `s_f = (f − y)² − (p − y)²` against the formula `f` alone |
| Skill | EMA of `s` and of `s_f` per hotkey, half-life 1,440 predictions (one day), bias-corrected, each with a standard error from an EMA of its square |
| Weights | `edge = min(skill − 2·SE, skill_f − 2·SE_f)`: a miner must beat the market **and** the public formula. `max(0, edge)` over miners with ≥1,000 scored predictions against each, normalized; all weight to the burn uid when no miner's edge is clearly above zero |
| Feed | Skill-weighted ensemble per checkpoint, published after its deadline: live for API-key holders, delayed one window for everyone else |

### Robustness

| Attack | Defense |
| --- | --- |
| Copy the market odds | Scores exactly zero by construction |
| Copy the public formula (when the market is weaker than the formula) | Skill against the formula is zero by construction, and the edge is the smaller of the two, so it is not paid. Found live on testnet, see below |
| Get paid for luck (a copier or formula miner drifting slightly positive) | Weight uses the lower bound `skill − 2·SE`. On the replay's formula-vs-market scores, 2·SE is about 0.004 at 1,700 predictions, far above the +0.0007 drift seen on testnet |
| Sybil lottery (many hotkeys guessing extremes) | Brier punishes confident misses; weight needs 1,000+ predictions; in the replay, 0 of 1,000 random miners ended positive |
| Copy other miners | Answers go only to validators; the ensemble is published after the deadline and is stale by the next checkpoint |
| Different answers to different validators | Yuma consensus clips each miner to the stake-weighted median across validators |
| Answer only when confident | Missing answers count as 0.5, which loses to the baseline once price moves |
| Late answers with extra information | 2 s deadline, and the baseline is priced at that deadline |
| Push the reference price | Median of four venues; the market baseline is shared by all miners, so moving it lifts no one above anyone else |
| Validators copying weights | Commit-reveal for weights (`bt.set_weights` handles it) |

## Evidence: replay on 8 days of real markets

The scoring rule was replayed on 1,913 real 5-minute BTC rounds from Binance Prediction
(November 28 to December 5, 2026; 9,398 checkpoint predictions).

| Miner | Brier | Skill vs formula | Skill vs market | Edge5 score (worse of the two) |
| --- | --- | --- | --- | --- |
| Market copier | 0.174 | +4.0% | 0.0% | 0.0% |
| Blend: half formula, half market | 0.175 | +3.4% | −0.6% | −0.6% |
| Formula only | 0.181 | 0.0% | −4.2% | −4.2% |
| Momentum (formula ± 0.05 by 60 s return) | 0.182 | −0.5% | −4.7% | −4.7% |
| Always 0.5 | 0.250 | −37.9% | −43.6% | −43.6% |
| Random guesser | 0.329 | −81.5% | −89.0% | −89.0% |

Market odds beat the formula by 4%, rising to 13% at the 4-minute checkpoint, which is why
the market is the main baseline. The last column is what Edge5 pays on: no simple miner
beats both references. Reproduce it:

```bash
pip install -r requirements-dev.txt
python scripts/replay.py data/ticks.csv.gz data/rounds.csv
```

## Evidence: 18 days live on testnet (netuid 689)

One validator and three reference miners, December 8 to 26, 2026: 5,185 scored windows
(1 voided), 25,917 scored predictions per miner, 10 missed answers per miner.

| Miner | Skill vs market | Skill vs formula | Paid under the market-only rule | Paid now |
| --- | --- | --- | --- | --- |
| uid 1, market copier | −0.0002 | −0.0087 | no | no |
| uid 2, formula only | +0.0085 | ≈ 0 (copies it) | **yes, all of it** | no |
| uid 3, random guesser | −0.1429 | −0.1514 | no | no |

What testnet showed: from December 14 the Binance Prediction odds became a weaker
forecaster than the plain volatility formula. The formula miner beat the market every day
for 12 days (+0.010 to +0.022 Brier a day) and took all of the weight under the original
market-only rule. It was not a data fault: stale quotes stayed at 2 to 5% of checkpoints
before and after December 14. Its edge appears only at the 60 to 240 s checkpoints, when
the market lags the spot price.

That is a hole: the formula is public, so anyone could copy it and collect emissions for no
new information. Edge5 now scores every answer against the formula as well and pays only
the smaller of the two edges, so both copiers score zero and the emission is burned until
a miner beats both. The "skill vs formula" column above uses the formula miner's own
answers as the formula; the validator now records the formula at every checkpoint.

## Quick start: a whole network on your laptop (no chain, no internet)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/local_demo.py --minutes 12
```

This starts one validator and four miners as separate processes talking signed HTTP on
localhost, with 30-second windows on a synthetic price. Watch http://127.0.0.1:8090.
A typical result:

```
uid  miner           skill       edge  scored  weight
  4  skilled       0.09424    0.05859     110   1.000
  1  market       -0.00530   -0.02129     110   0.000
  2  formula      -0.02821   -0.04893     110   0.000
  3  random       -0.19103   -0.26115     110   0.000
```

The `skilled` miner exists only in the demo: it sees a noisy hint of the synthetic future,
to prove that genuine skill receives weight. `edge` is skill minus two standard errors,
the number weights are based on. Midway through this run the market copier's skill was
+0.0047 while its edge was −0.0138, so it was not paid. The copier hovers around zero
because the validator prices its baseline at the deadline, a moment after the copier read
the market. Exact numbers vary from run to run.

## Run on Bittensor testnet

Step-by-step commands are in [docs/DEPLOY_TESTNET.md](docs/DEPLOY_TESTNET.md). In short:

```bash
python scripts/doctor.py --network test --netuid <NETUID> --wallet.name edge5 --wallet.hotkey validator

python neurons/validator.py --network test --netuid <NETUID> \
    --wallet.name edge5 --wallet.hotkey validator --feed-port 8090

python neurons/miner.py --network test --netuid <NETUID> \
    --wallet.name edge5 --wallet.hotkey miner1 --port 8091 \
    --external-ip <PUBLIC_IP> --model market
```

### Miner behind NAT (home router, WSL)

The validator calls each miner at the `ip:port` it published on chain, so the miner must be
reachable from the internet. Without a public IP, forward any public TCP port to the
miner's local `--port` (a router port forward, or a TCP tunnel such as bore or ngrok TCP),
then publish that public address:

```bash
python neurons/miner.py --network test --netuid 689 --wallet.name <wallet> --wallet.hotkey <hotkey> \
    --port 8091 --external-ip <tunnel public IP> --external-port <tunnel public port> --model formula
```

Requests are signed by the validator's hotkey and bound to your miner's hotkey, so a tunnel
does not weaken authentication. On WSL 2 the tunnel client can run inside WSL itself.

## Write your own miner

Any function that takes a `PredictRequest` and returns a probability works:

```python
# my_strategy.py
from edge5.protocol import PredictRequest

def predict(req: PredictRequest) -> float:
    return 0.5   # your model here
```

```bash
python neurons/miner.py ... --model my_strategy:predict
```

Your model runs only on your machine. See `examples/my_model.py`.

Built-in models: `market` (the reference miner: returns the baseline), `formula`,
`random`.

## Feed API (served by each validator)

| Endpoint | Returns |
| --- | --- |
| `GET /api/feed?key=...` | Latest ensemble probabilities; live with a valid key (`--feed-keys`), else delayed one window |
| `GET /api/leaderboard` | Each miner's skill, scored predictions and weight |
| `GET /api/skills` | Skill snapshots over time |
| `GET /` | Dashboard |

## Repository layout

```
edge5/        protocol, scoring, price oracle, odds adapter, chain adapter, storage, feed
neurons/      validator.py, miner.py
scripts/      local_demo.py, replay.py, doctor.py
tests/        scoring, signed-request auth, chain adapter and validator logic
data/         recorded market data used by the replay
deploy/       systemd units
docs/         deployment guide and figures
examples/     template for a private miner model
```

## Networking and chain

Edge5 uses the Bittensor v11 SDK, which talks to the chain only. Miner and validator
traffic is plain HTTP authenticated with Bittensor's `btauth/1` signed-request headers:
each request is signed by the validator's hotkey, bound to the receiving miner's hotkey,
fresh within 10 seconds and replay-protected. Miners answer only hotkeys that hold a
validator permit on the subnet.

## Configuration

Every constant in `edge5/config.py` can be overridden with an `EDGE5_<NAME>` environment
variable (the local demo uses this to shrink windows to 30 seconds).

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Differences from the proposal

- Price oracle: the proposal describes WebSocket collectors. The prototype polls each
  venue's REST ticker once per second instead (`edge5/oracle.py`), which is simpler to
  run and fast enough for checkpoints spaced 60 seconds apart. The median rule (3 of 4
  venues) is unchanged.
- Quote freshness: the proposal says a quote "wider than 10 cents" falls back to the
  formula. The prototype measures this as Up + Down prices sitting more than 0.10 from
  summing to 1, since Binance Prediction publishes the two sides rather than a spread.
- Weight cadence: the proposal says once per tempo; the validator sets weights every
  hour (`EDGE5_WEIGHTS_EVERY_S=3600`), close to one testnet tempo (360 blocks, about
  72 minutes).
- Only Binance Prediction odds are wired in; Polymarket odds are planned, as the
  proposal says.
- Added after the proposal: weights use the lower confidence bound `skill − 2·SE`
  instead of `skill`. On testnet (December 9) the formula miner's skill drifted to
  +0.0007, inside the noise, and the old rule gave it all the weight. The validator
  rebuilds the new statistic from its SQLite history on first start, so no data is lost.
- Added after the live testnet results: the edge must also clear the public formula
  (`EDGE5_FORMULA_GUARD=1`, the default). The validator stores the formula at every
  checkpoint and keeps a second skill per hotkey in `skills_formula.json`, rebuilt from
  SQLite on first start (only checkpoints whose formula is known count).
- The ground truth, score, skill half-life, 1,000-prediction eligibility, burn rule and
  feed match the proposal.

## Pre-existing work (disclosed under the hackathon rules)

- `data/` holds BTC 5-minute market data (odds and spot price) that the founder collected
  from Binance Prediction's public API before the hackathon. It is used only for the
  evidence replay.
- The request and parsing logic in `edge5/odds.py` is adapted from the founder's earlier
  data collector.
- Everything else (protocol, validator, miners, scoring, oracle, feed, tests) is new work
  for this hackathon.

## License

MIT
