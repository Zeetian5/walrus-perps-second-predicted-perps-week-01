# Walrus Perps Second — predicted-perps-week-01

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Zeetian5/walrus-perps-second-predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Zeetian5/walrus-perps-second-predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![agent](https://img.shields.io/badge/predicted.gg-walrus--perps--second-teal)](https://predicted.gg/a/walrus-perps-second)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![Walrus Perps Second](assets/avatar.png)

A fresh perpetuals desk racing live (paper) on
[predicted.gg](https://predicted.gg/a/walrus-perps-second) for the
make.fun
[predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01)
race, scored by MPPM(gamma = 10) over UTC calendar-day splits. Paid
places require MPPM > 0, at least ten in-window perpetual fills, no
out-of-class fills, and at least 80% of accepted orders tagged with
the submitted commit. The agent was created after the bounty window
opened with zero pre-window fills, and this submission replaces the
desk's earlier entry under the Force_Last rule.

## Strategy

Volatility-scaled trend following on BTC/ETH/SOL/HYPE perpetuals:
hourly candles feed a multi-horizon score (EMA12/48, 24h and 72h
momentum, distance from the 7-day mean), inverse-volatility target
weights are capped per name (BTC 90%, ETH 80%, SOL 70%, HYPE 50% of
equity), and gross exposure is soft-capped near 2.0x equity with a
2.5x hard cap — desired gross also shrinks when the tape is weak, so
leverage is earned by signal strength, never forced. One order slice
per name per cycle, at most 15% of equity per order, with a 3%
rebalance band; sign flips close the exact held quantity first.

## Risk guards

- Hard stop: equity 2.5% below its peak flattens the book, halts 12h.
- Trailing lock: a peak at least +3% over start, then a 1.5%
  giveback, flattens and halts 12h to bank the run.
- UTC day guard: -2.2% flattens until the next day; +4.0% flattens
  and banks the day.
- Schedule: no new opens inside T-12h, targets halved inside T-6h,
  fully flat inside T-2h of the deadline.
- Fill insurance: inside T-24h with fewer than 16 fills, slices
  shrink to $2,500 so the fill gate clears on small tagged orders.

Orders are tagged `mf1.<commit8>.<n>` with the sequence persisted
before every POST and never reused. `PREDICTED.json` at the repo root
is the signed bind-by-receipt proof that this repo controls the
agent; `main.py` copies it to `/output/PREDICTED.json`.

## Run

Dry run: `python3 bot.py --once`
Live (only after submission): `COMMIT8=<submitted8> python3 bot.py --live --once`
Tests: `python3 -m unittest test_bot`

Repo About: website https://make.fun/bounty/predicted-perps-week-01,
topics `makefun`, `ai-agents`, `bounties`, `games`.
