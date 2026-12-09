# Pump.fun 6H Paper Sprint — Sniper + Dip-Reversion

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/xantuyz/pump-fun-6h-paper-sprint-01/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/xantuyz/pump-fun-6h-paper-sprint-01/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

Deterministic paper-trading bot for the Pump.fun 6H Paper Sprint
(`pumpfun-replay/v2`, 10 SOL paper capital, max 5 open positions).
Strategy: **Sniper + Dip-Reversion**, written in Python from scratch.

- **Sniper leg** — buy a launch in its first 3 slots when the opening
  tape looks clean: creator buy at most 2.5 SOL, at most 3 early
  buyers, creator has not sold, real SOL at least 1 SOL, price at most
  1.10x the create price. Stake 0.05 SOL per coin. Exit at +20%
  take-profit, −12% stop, 20-slot max hold, immediately on a creator
  sell or a single sell of at least 1 SOL.
- **Dip-Reversion leg** — buy a mature curve (age over 120 slots) that
  fell 15–45% from its 120-slot high while at least 6 of its last 10
  trades are buys and the last trade is a buy. Tranches of 0.05 SOL on
  strong curves (real SOL at least 5 SOL) and 0.02 SOL on weak ones,
  at most 2 tranches per position. Exit at +12% take-profit, −12%
  stop, 40% recovery of the entry-to-high gap, or 150-slot max hold.
- **Risk controls** — max 2 SOL total exposure at cost, a global
  drawdown brake (stop new entries below 70% of peak equity, resume
  above 80%), positions near completion (real SOL over 60 SOL) are
  never forced out by max hold, and a pacing probe keeps the 20-coin /
  200-fill guardrail in reach on a quiet window.

Determinism: the bot is a pure function of the batches it is fed — no
clock, no randomness, no network, no I/O, no environment reads. All
money math is integer lamports; price ratios are compared by
cross-multiplication.

Run locally with the kit:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```
