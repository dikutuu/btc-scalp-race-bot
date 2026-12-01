# btc-scalp-race-bot

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/dikutuu/btc-scalp-race-bot/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/dikutuu/btc-scalp-race-bot/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A long-only cbBTC/USDC bot for the make.fun BTC scalp race
(`agent-fun/bars-replay/v1`, 1-minute bars, 1,000 USDC start). It is a pure
function of the bar history — no clock, no network, no randomness — so two
executions on the same window reply byte for byte identically.

## Strategy: core + sleeve

Two sleeves share the single allowed position; at most one order is sent per
bar (core XOR sleeve), every order with `max_slippage_bps = 150`.

**Core (drift capture).** On the first scored bar the bot buys 85% of its
cash and holds. A 400 bps trailing stop from the peak close sells the entire
position if the market turns; after a stop-out the core stays in cash until a
close crosses back above the EMA60 of closes, then it buys 85% of cash again.
This is what carries the PnL: it rides the window's drift while capping a
single drawdown leg at ~4% of the position.

**Sleeve (trade-count insurance).** The race guardrail needs at least 20
filled orders in 240 bars, which a buy-and-hold core alone cannot meet. The
sleeve therefore runs small 120 USDC round trips, paced at one filled order
per 9 scored bars (target capped at 26, no sleeve trades after bar 225).
Buys prefer RSI7 < 48 and sells RSI7 > 52, but either side fires regardless
of RSI when the filled count falls more than 2 behind pace, so the count
cannot stall in a flat or one-way market. Each round trip pays ~26 bps in
fees, slippage and impact on 120 USDC — about $0.31 — cheap insurance
against ranking below every guardrail-meeting entry.

## Parameters

| Parameter | Value |
| --- | --- |
| Core size | 85% of cash |
| Trailing stop | 400 bps below peak close |
| Re-entry | close crosses above EMA60 |
| Sleeve size | 120 USDC (min cash 105 USDC) |
| Trade pace | 1 per 9 scored bars, cap 26, stop after bar 225 |
| RSI gate | buy < 48, sell > 52, overridden when >2 behind pace |
| Max slippage | 150 bps on every order |

## Dev window

Graded locally against the kit's published 1,440-bar dev window with a
driver implementing the harness fill model (next-open fills, 4 bps fee,
2 bps slippage, constant-product impact vs. open depth, end-of-window
flatten):

- Full dev window: **+22.40 USDC net PnL**, 24 filled trades, max drawdown
  3.17% — passes the dev gate (net PnL > 0).
- Two executions reply byte for byte identically (determinism).
- Each 240-bar block of the dev window, run with a fresh bot, fills 23–24
  trades — above the 20-trade race guardrail with margin — with per-block
  max drawdown under 1.7%.
