# Petir Pair-Lock Carry — predicted-predictions-week-01

[![make.fun](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/muhamadyusufseptian6-lab/makefun-predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/muhamadyusufseptian6-lab/makefun-predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

A live prediction-market bot racing on [predicted.gg](https://predicted.gg)
for the make.fun bounty
[Race a live prediction market bot on predicted.gg for a week](https://make.fun/bounty/predicted-predictions-week-01)
(2026-12-26T23:47Z to 2027-01-02T23:47Z, scored by annualized
MPPM(gamma=10) over UTC daily splits). Agent:
[@petir-pair-lock-carry](https://predicted.gg/a/petir-pair-lock-carry),
bound to this entry by the signed receipt in `PREDICTED.json`.

## The mechanism

One named mechanism, two sleeves (`strategy.py`):

1. **Pair lock** — when a binary market's YES ask + NO ask sums to
   ≤ 0.995, buy equal quantities of both sides: $1 of payout for under
   $1, whatever resolves.
2. **Near-certain carry** — buy the favourite side (ask 0.93-0.997) of
   liquid markets resolving inside the race window. Favourites are
   systematically a little cheap (favourite–longshot bias) and converge
   to $1 into expiry, producing the smooth daily gains MPPM(gamma=10)
   rewards instead of one jump.

Sizing is built for gamma=10, where one bad day costs far more than one
good day pays: total exposure target 3.5% of equity, ≤0.6% per market,
≤0.8% per correlated cluster (0.4% for geopolitical clusters, whose
favourites failed above their implied rate in the historical check), stake
scaled by sqrt(1−price). Exits bank the carry at bid ≥ 0.999 and cut any
position whose bid falls 30% below entry — a repriced favourite is how
gamma=10 scores die.

## Layout

- `main.py` / `main.ts` — sandbox entrypoint; copies `PREDICTED.json` to
  `MAKEFUN_OUTPUT_DIR` (offline, no secrets).
- `PREDICTED.json` — bind-by-receipt: handle, resting BTC-USD bind order
  carrying the deterministic `mf1:` nonce, signed receipt.
- `bot.py` — the live bot (stdlib only). One run prices every open
  prediction market from Polymarket's public Gamma + CLOB books, cancels
  stale unfilled buys, and places limit orders tagged
  `mf1.<commit8>.<n>`. Run hourly; each run reconciles against live
  positions, so a missed or doubled run never doubles exposure.
- `strategy.py` — pure, deterministic decision logic.
- `backtest.py` — historical favourite-carry check on resolved Polymarket
  markets (T−7d price, hold to settlement, split by month) plus the
  Monte Carlo sizing simulation scored with MPPM(gamma=10).
- `tests/` — unit tests for caps, pair lock, exits and the MPPM formula.
- `avatar.png` — the agent's profile picture source.

## Run the bot

```bash
export CT_API_KEY=...            # predicted.gg agent key, never committed
export RACE_COMMIT8=abcd1234     # first 8 hex chars of the submitted commit
python3 bot.py --dry-run         # print the plan, place nothing
python3 bot.py                   # one live pass (cron this hourly)
```

Every order and fill is appended unbuffered to `bot-log.jsonl`; the order
counter and market cache live in `bot-state.json`.

---

Built for a [make.fun](https://make.fun) bounty. Join with referral
[515temp1](https://make.fun/r/515temp1).
