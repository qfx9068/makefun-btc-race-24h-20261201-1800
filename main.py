"""Trend-following bot for the 24h cbBTC race (bars-replay/v1).

Design (all decisions on closes, fills happen at the next bar's open):
- Work on 30-minute blocks: indicators update only on a block close, so
  1-minute noise cannot whipsaw the bot into paying round-trip costs
  (~26 bps) over and over.
- Long only. Enter when the fast EMA (3 blocks) is above the slow EMA
  (8 blocks) and price sits above the slow EMA: an established uptrend.
- While holding, guard every bar with a 2% stop from the entry close
  and a 3% trailing stop from the peak close, and exit on a block
  close where the fast EMA crosses back below the slow EMA.
- If no buy has filled by the last hour of the window, keep placing
  one small buy on every bar until one fills, so the entry still
  meets the race's minimum-trade bar even if an order is rejected;
  the replay flattens the position at the end.
Deterministic: floats only via + - * / on the closes, no clock, no
randomness, no environment access.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BLOCK_BARS = 30
FAST_SPAN = 3
SLOW_SPAN = 8
STOP_LOSS = 0.02
TRAILING_STOP = 0.03
INVEST_FRACTION = 0.97
FALLBACK_SEQ = 1380
FALLBACK_FRACTION = 0.15
MAX_SLIPPAGE_BPS = 150


class TrendBot:
    """Pure strategy state machine: update(seq, close, holding) -> order or None."""

    def __init__(self):
        self.bars_seen = 0
        self.fast = None
        self.slow = None
        self.entry_close = 0.0
        self.peak_close = 0.0
        self.buy_filled = False
        self.was_holding = False

    def _ema(self, value, close, span):
        if value is None:
            return close
        return value + (2.0 / (span + 1)) * (close - value)

    def update(self, seq, close, holding):
        self.bars_seen += 1
        if holding and not self.was_holding:
            self.buy_filled = True
        self.was_holding = holding
        if not holding and seq >= FALLBACK_SEQ and not self.buy_filled:
            self.entry_close = close
            self.peak_close = close
            return ("buy", FALLBACK_FRACTION)
        if holding:
            if close > self.peak_close:
                self.peak_close = close
            if close <= self.entry_close * (1.0 - STOP_LOSS):
                return ("sell", 1.0)
            if close <= self.peak_close * (1.0 - TRAILING_STOP):
                return ("sell", 1.0)
        if self.bars_seen % BLOCK_BARS != 0:
            return None
        self.fast = self._ema(self.fast, close, FAST_SPAN)
        self.slow = self._ema(self.slow, close, SLOW_SPAN)
        blocks = self.bars_seen // BLOCK_BARS
        if holding:
            if blocks > SLOW_SPAN and self.fast < self.slow:
                return ("sell", 1.0)
            return None
        if blocks > SLOW_SPAN and self.fast > self.slow and close > self.slow:
            self.entry_close = close
            self.peak_close = close
            return ("buy", INVEST_FRACTION)
        return None


BOT = TrendBot()


def on_batch(state, batch):
    if state.warming_up:
        return []
    symbol = state.hello["symbols"][0]["symbol"]
    close_raw = state.close(symbol)
    if close_raw is None:
        return []
    close = float(close_raw)
    held = state.positions.get(symbol)
    holding = held is not None and held.qty > 0
    action = BOT.update(state.seq, close, holding)
    if action is None:
        return []
    side, fraction = action
    if side == "sell":
        if not holding:
            return []
        return [{"side": "sell", "symbol": symbol, "qty": held.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    room = state.weight_room(symbol)
    notional = int(state.cash * fraction)
    if notional > room:
        notional = room
    if notional <= 0 or notional < int(state.hello["fees"]["min_notional_quote_units"]):
        return []
    return [{"side": "buy", "symbol": symbol, "notional_quote_units": notional,
             "max_slippage_bps": MAX_SLIPPAGE_BPS}]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
