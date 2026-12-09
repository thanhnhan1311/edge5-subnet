# Deploying Edge5 on Bittensor testnet

This guide takes a fresh Linux server to a live Edge5 subnet on testnet: one validator and
three reference miners, with the dashboard public on port 8090.

## 0. What you need

- A Linux server (Ubuntu 22.04 or 24.04, 2 vCPU, 4 GB RAM) in a region where the
  binance.com public APIs answer, for example Singapore or Japan. US addresses are blocked
  by Binance.
- Open TCP ports: 8090 (dashboard) and 8091 to 8093 (miners).
- Testnet TAO for the subnet creation cost, three miner registrations and some stake for
  the validator. Step 3 shows how to read the current costs.

## 1. Install

```bash
sudo apt update && sudo apt install -y python3-venv git tmux
sudo timedatectl set-ntp true        # windows are clock-aligned: keep the clock synced
git clone https://github.com/<you>/edge5-subnet.git
cd edge5-subnet
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
btcli config set network test        # btcli ships with the bittensor package
```

## 2. Wallets

```bash
btcli wallet create -w edge5                   # coldkey plus a "default" hotkey
btcli wallet new-hotkey -w edge5 -H validator
btcli wallet new-hotkey -w edge5 -H miner1
btcli wallet new-hotkey -w edge5 -H miner2
btcli wallet new-hotkey -w edge5 -H miner3
btcli wallet list                              # shows the coldkey address for testnet TAO
btcli wallet balance edge5
```

Write every mnemonic on paper. Never paste them anywhere.

## 3. Create and activate the subnet

```bash
btcli subnets create-cost                      # current cost in testnet TAO
btcli subnets create -w edge5 -H validator     # prints the new NETUID
export NETUID=<the number it printed>
btcli subnets show $NETUID
```

The hotkey used here becomes the subnet-owner hotkey. It also runs the validator.

After the chain's activation delay, start emissions:

```bash
btcli tx start-call --netuid $NETUID -w edge5   # retry later if it says too early
```

Turn on commit-reveal for weights and allow single-uid weight vectors:

```bash
btcli tx set-hyperparameter --netuid $NETUID --name commit_reveal_weights_enabled --value true -w edge5
btcli tx set-hyperparameter --netuid $NETUID --name min_allowed_weights --value 1 -w edge5
btcli subnets hyperparameters $NETUID
```

## 4. Register the miners

```bash
btcli subnets burn-cost $NETUID
btcli subnets register --netuid $NETUID -w edge5 -H miner1
btcli subnets register --netuid $NETUID -w edge5 -H miner2
btcli subnets register --netuid $NETUID -w edge5 -H miner3
```

## 5. Stake on the validator

```bash
btcli tx add-stake --hotkey edge5/validator --netuid $NETUID --amount-tao 10 -w edge5
btcli subnets metagraph $NETUID                # the validator row should show a permit
```

## 6. Check the server

```bash
python scripts/doctor.py --network test --netuid $NETUID --wallet.name edge5 --wallet.hotkey validator
```

You want at least 3 of 4 exchanges OK, the Binance Prediction odds OK, and the hotkey
registered. If the odds API is blocked, run the validator with `--odds none`; it then
uses the volatility formula as its baseline.

## 7. Run

### Quick start with tmux

```bash
export IP=$(curl -s ifconfig.me)

tmux new -d -s validator ".venv/bin/python neurons/validator.py --network test --netuid $NETUID \
  --wallet.name edge5 --wallet.hotkey validator --state-dir ~/edge5-state --feed-port 8090"

tmux new -d -s miner1 ".venv/bin/python neurons/miner.py --network test --netuid $NETUID \
  --wallet.name edge5 --wallet.hotkey miner1 --port 8091 --external-ip $IP --model market"
tmux new -d -s miner2 ".venv/bin/python neurons/miner.py --network test --netuid $NETUID \
  --wallet.name edge5 --wallet.hotkey miner2 --port 8092 --external-ip $IP --model formula"
tmux new -d -s miner3 ".venv/bin/python neurons/miner.py --network test --netuid $NETUID \
  --wallet.name edge5 --wallet.hotkey miner3 --port 8093 --external-ip $IP --model random"

tmux ls                     # tmux attach -t validator to watch; Ctrl+B then D to leave
```

### 24/7 with systemd

```bash
cp deploy/miners.env.example deploy/miners.env    # set NETUID and EXTERNAL_IP
sudo cp deploy/edge5-validator.service deploy/edge5-miner@.service /etc/systemd/system/
sudo nano /etc/systemd/system/edge5-validator.service   # set User, paths and NETUID
sudo systemctl daemon-reload
sudo systemctl enable --now edge5-validator edge5-miner@miner1 edge5-miner@miner2 edge5-miner@miner3
journalctl -u edge5-validator -f
```

Open the firewall if needed: `sudo ufw allow 8090:8093/tcp`, plus your provider's
security group.

## 8. Verify

- `btcli subnets metagraph $NETUID` shows an axon for each miner and a recent update for
  the validator after its first weights.
- The dashboard at `http://<server-ip>:8090` fills in as windows close.
- The validator log prints one line per checkpoint and one per closed window:

```
2026-12-20T08:15:00Z +120s  miners=3 answered=3  baseline=0.612 (market)  ensemble=0.612
window 2026-12-20T08:15:00Z closed UP (97352.61 -> 97391.05)
```

Miners become eligible after 1,000 scored predictions, about 17 hours. With the three
reference miners nobody beats the market by more than two standard errors, so the weight
goes to the burn uid. That is the intended behavior: only a miner with real edge earns.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `set_weights failed ... rate limit` | Normal just after start; the validator retries every hour |
| Weight setting fails with too few weights | `btcli tx set-hyperparameter --netuid $NETUID --name min_allowed_weights --value 1 -w edge5` |
| `checkpoint ... unscored: no baseline` | Price oracle still warming up (needs 5 minutes of prices), or fewer than 3 exchanges reachable |
| Miners answer 403 | The validator hotkey has no validator permit yet: add stake, then wait up to 5 minutes |
| Binance odds blocked | Move the server to another region, or run the validator with `--odds none` |
| Miners answer 401 with a stale-request error | Clocks drift apart: run `sudo timedatectl set-ntp true` on every machine |
| `doctor.py` says the validator hotkey is not registered | `btcli subnets register --netuid $NETUID -w edge5 -H validator` |
| Weight setting fails for lack of stake | Add stake to the validator hotkey (step 5) until the chain's minimum is met |
