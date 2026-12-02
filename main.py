"""BTC scalp race bot for agent-fun/bars-replay/v1 (make.fun btc-race-4h-20261201-1000).

Two sleeves share one long-only position in CBBTC:

- CORE (drift capture): buy 85% of cash on the first scored bar and hold it.
  A 400 bps trailing stop from the peak close sells the whole position; after
  a stop-out the core re-enters only when a close crosses back above EMA60.
  If a stop sell is rejected (slippage gap, missing fill bar), the core is
  put back on so the stop re-arms on the next bar.
- SLEEVE (trade-count insurance): 120 USDC round trips paced so the filled
  order count stays on schedule for the >=20-trades-in-240-bars guardrail
  (target 1 trade per 9 scored bars, capped at 26, none after bar 225).
  Buys prefer RSI7 < 48 and sells RSI7 > 52, but either fires regardless of
  RSI when the count falls more than 2 behind pace.

At most one order per batch (core XOR sleeve). Every order carries
max_slippage_bps=150. The bot is a pure function of the bar history: no wall
clock, no network, no randomness, so two executions reply identically.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 150
MIN_NOTIONAL = 100_000_000        # 100 USDC in quote units
CORE_NUM, CORE_DEN = 85, 100      # the core spends 85% of cash
STOP_NUM, STOP_DEN = 9600, 10000  # trailing stop: exit below 96% of peak close
SLEEVE_NOTIONAL = 120_000_000     # 120 USDC per sleeve buy
SLEEVE_MIN_CASH = 105_000_000     # sleeve buys only with >= 105 USDC cash
TRADE_TARGET_CAP = 26
TRADE_PACE_BARS = 9
LAST_SLEEVE_BAR = 225
EMA_PERIOD = 60


class Bot:
    def __init__(self):
        self.closes = []        # float closes of every CBBTC bar, warmup included
        self.ema = None         # EMA60 of closes
        self.prev_close = None  # float close before the latest one
        self.prev_ema = None    # EMA60 before the latest close
        self.core_held = False
        self.stopped_out = False
        self.peak_close = None  # raw int close, the trailing-stop anchor
        self.sleeve_qty = 0     # raw qty of the position owned by the sleeve
        self.trades = 0         # filled orders (client_id not starting "_")
        # The harness rejects any client_id already used in the run
        # (duplicate_client_id), so every order gets a fresh per-role id.
        self._order_seq = {"corebuy": 0, "coresell": 0, "sleevebuy": 0, "sleevesell": 0}

    def _cid(self, role):
        """A client_id unique within this run, e.g. 'sleevebuy-3'."""
        self._order_seq[role] += 1
        return f"{role}-{self._order_seq[role]}"

    def _rsi7(self):
        """RSI over the last 7 close-to-close diffs; 50.0 until 8 closes exist."""
        closes = self.closes
        if len(closes) < 8:
            return 50.0
        gains = 0.0
        losses = 0.0
        for i in range(len(closes) - 7, len(closes)):
            diff = closes[i] - closes[i - 1]
            if diff > 0:
                gains += diff
            elif diff < 0:
                losses -= diff
        avg_gain = gains / 7.0
        avg_loss = losses / 7.0
        if avg_loss == 0.0:
            return 100.0 if avg_gain > 0.0 else 50.0
        return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)

    def _apply_fills(self, state, batch):
        for fill in batch.get("fills", []):
            cid = fill.get("client_id") or ""
            if fill.get("status") != "filled":
                # A rejected coresell (e.g. max_slippage on a gap down, or
                # no_bar at the fill minute) leaves the position open: put
                # the core back on so the trailing stop re-arms next bar
                # instead of leaving the position unmanaged.
                if cid.startswith("coresell-"):
                    self.core_held = True
                    self.stopped_out = False
                continue
            if not cid.startswith("_"):
                self.trades += 1
            qty = int(fill.get("qty") or 0)
            if cid.startswith("corebuy-"):
                self.core_held = True
                close = state.close(SYMBOL)
                if close is not None:
                    self.peak_close = close
            elif cid.startswith("coresell-"):
                self.sleeve_qty = 0
            elif cid.startswith("sleevebuy-"):
                self.sleeve_qty += qty
            elif cid.startswith("sleevesell-"):
                self.sleeve_qty = max(0, self.sleeve_qty - qty)

    def on_batch(self, state, batch):
        self._apply_fills(state, batch)

        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break

        close_raw = None
        if bar is not None:
            close_raw = int(bar["c"])
            close_f = close_raw / 100000.0
            self.prev_close = self.closes[-1] if self.closes else None
            self.prev_ema = self.ema
            self.closes.append(close_f)
            k = 2.0 / (EMA_PERIOD + 1)
            self.ema = close_f if self.ema is None else close_f * k + self.ema * (1.0 - k)
            if self.core_held and (self.peak_close is None or close_raw > self.peak_close):
                self.peak_close = close_raw

        held = state.positions.get(SYMBOL)
        pos_qty = held.qty if held is not None else 0
        if self.sleeve_qty > pos_qty:
            self.sleeve_qty = pos_qty

        if bar is None or state.warming_up:
            return []

        # --- CORE sleeve ---------------------------------------------------
        if self.core_held:
            if (
                self.peak_close is not None
                and pos_qty > 0
                and close_raw * STOP_DEN < self.peak_close * STOP_NUM
            ):
                self.core_held = False
                self.stopped_out = True
                return [
                    {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": pos_qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._cid("coresell"),
                    }
                ]
        elif not self.stopped_out:
            amount = state.cash * CORE_NUM // CORE_DEN
            if amount >= MIN_NOTIONAL:
                return [
                    {
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": amount,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._cid("corebuy"),
                    }
                ]
        else:
            # Stopped out: re-enter when a close crosses above EMA60.
            if (
                len(self.closes) >= EMA_PERIOD
                and self.prev_close is not None
                and self.prev_ema is not None
                and self.ema is not None
                and self.prev_close <= self.prev_ema
                and self.closes[-1] > self.ema
            ):
                amount = state.cash * CORE_NUM // CORE_DEN
                if amount >= MIN_NOTIONAL:
                    self.stopped_out = False
                    return [
                        {
                            "side": "buy",
                            "symbol": SYMBOL,
                            "notional_quote_units": amount,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                            "client_id": self._cid("corebuy"),
                        }
                    ]

        # --- SLEEVE: keep the filled-order count on pace -------------------
        scored_bars = state.seq - state.warmup_bars + 1
        want = min(TRADE_TARGET_CAP, scored_bars // TRADE_PACE_BARS)
        if self.trades < want and scored_bars <= LAST_SLEEVE_BAR:
            rsi = self._rsi7()
            behind = self.trades < want - 2
            if self.sleeve_qty == 0:
                amount = min(SLEEVE_NOTIONAL, state.cash)
                if amount >= SLEEVE_MIN_CASH and (rsi < 48.0 or behind):
                    return [
                        {
                            "side": "buy",
                            "symbol": SYMBOL,
                            "notional_quote_units": amount,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                            "client_id": self._cid("sleevebuy"),
                        }
                    ]
            elif rsi > 52.0 or behind:
                return [
                    {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": self.sleeve_qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._cid("sleevesell"),
                    }
                ]
        return []


_bot = Bot()
makefun_bars.run(_bot.on_batch)
