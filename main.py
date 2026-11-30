"""Dual-mode BTC trading bot for make.fun `btc-race-24h-20261130-0200`.

Final strategy (chosen by measurement on the dev window, see README.md):
a Donchian-breakout trend system. It buys the whole equity (one slice,
capped so its own price impact stays under IMPACT_CAP_BPS against the
latest pool depth) when the close makes a new 120-bar high, and sells the
whole position when the close makes a new 120-bar low, at a stop-loss, or
in the last bars of the 1,440-bar window. It holds through multi-hour
swings and stays flat in chop: 3 round trips on the dev window.

The file also carries the other modes researched on the dev window
(EMA trend cross, pullback, RSI/Bollinger mean reversion, dip-recovery,
add-on pyramiding). All of them lost money or broke even on dev (see
README.md for the numbers), so they ship DISABLED by default; flip their
flags in PARAMS to re-enable them.

Risk: a hard stop halts new entries once equity has drawn down DD_STOP_PCT
from its peak; exits tighten and the book is flattened in the last bars of
the window (the bot counts batches, so it knows the end).
One reply per batch, at most 16 orders, max_slippage_bps 100 (1%) so a
fill more than 1% past the close it was decided on is refused and retried
on the next bar instead of chased. No clock, no network, no files, no
randomness: the same bars always give the same orders.

Run:  python3 -P -s main.py        (as the grader does)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# ---------------------------------------------------------------- parameters
# Defaults = the configuration that won the dev-window grid search (see README):
# Donchian breakout (120-bar high/low), full-size single slice, impact cap
# 20 bps, stop-loss 150 bps, no take-profit / trailing stop / time stop
# (the breakout exit dominates them), drawdown halt at 4.5%.
PARAMS = {
    # indicators
    "ema_fast": 12,
    "ema_slow": 48,
    "rsi_len": 14,
    "band_len": 20,
    # mean-reversion entry
    "z_entry": -1.8,
    "rsi_entry": 35.0,
    # dip entry: sharp drop over DIP_LOOKBACK bars, then a turn up
    "dip_on": False,
    "dip_lookback": 15,
    "dip_bps": 40,
    "dip_rsi_max": 45.0,
    "dip_turn_on": True,
    "dip_pyramid_step_bps": 25,
    "dip_slice_mult": 1.25,
    # add-on: pyramid into a winner while the trend is up
    "add_on": False,
    "add_step_bps": 30,
    # breakout entry: new N-bar high (Donchian), exit on new M-bar low
    "bo_on": True,
    "bo_lookback": 120,
    "bo_exit_lookback": 120,
    "bo_slice_mult": 1.0,
    "bo_trend_gate": False,  # require EMA fast above slow for a breakout entry
    # exit when the close falls back under the slow EMA (slower than a cross-down)
    "exit_below_slow": False,
    # exits (bps of the position's cost)
    "tp_bps": 0,          # 0 = no take-profit
    "sl_bps": 150,
    "trail_bps": 0,       # 0 = off; else exit if value falls this far below its peak
    "mr_exit_z": 0.0,
    "max_hold": 10000,    # effectively off; the breakout exit governs
    # sizing
    "slice_frac": 1.0,        # of equity per buy slice (full size)
    "impact_cap_bps": 20.0,   # own-impact cap per slice vs latest depth
    "mr_slice_mult": 0.6,     # mean-reversion buys are smaller
    "max_buys": 1,            # slices per position
    "max_exposure_frac": 1.0,  # of equity
    # risk / endgame (window is 1440 one-minute bars)
    "dd_stop_pct": 0.045,
    "end_tighten_seq": 1410,
    "end_flat_seq": 1435,
    "max_slip_bps": 100,
    # mode toggles (only the breakout is on by default; see README)
    "trend_on": False,
    "pullback_on": False,
    "mr_on": False,
}


class Ema:
    """EMA seeded as the mean of its first span of closes (as the baselines do)."""

    def __init__(self, span):
        self.span = span
        self.k = 2.0 / (span + 1)
        self.warm = []
        self.value = None

    def push(self, close):
        if self.value is None:
            self.warm.append(close)
            if len(self.warm) == self.span:
                self.value = sum(self.warm) / self.span
        else:
            self.value += self.k * (close - self.value)
        return self.value


class Strategy:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.closes = []
        self.fast = Ema(self.p["ema_fast"])
        self.slow = Ema(self.p["ema_slow"])
        self.prev_gap = None      # fast - slow on the previous bar
        self.gap = None           # fast - slow on this bar
        self.rsi_gain = None
        self.rsi_loss = None
        self.rsi_first = []
        self.last_close = None
        self.buys = 0             # slices bought into the current position
        self.entry_bar = None
        self.entry_mode = None    # "trend" | "pullback" | "mr" | "dip"
        self.last_buy_close = None
        self.peak_value = None    # peak position value since entry (trailing stop)
        self.peak_equity = None
        self.halted = False       # drawdown stop latched

    # -- indicators ------------------------------------------------------
    def _push(self, close):
        self.closes.append(close)
        if len(self.closes) > 240:
            del self.closes[: len(self.closes) - 240]
        f = self.fast.push(close)
        s = self.slow.push(close)
        self.prev_gap = self.gap
        self.gap = None if (f is None or s is None) else f - s
        if self.last_close is not None:
            ch = close - self.last_close
            up = ch if ch > 0 else 0.0
            dn = -ch if ch < 0 else 0.0
            if self.rsi_gain is None:
                self.rsi_first.append(ch)
                if len(self.rsi_first) == self.p["rsi_len"]:
                    self.rsi_gain = sum(x for x in self.rsi_first if x > 0) / self.p["rsi_len"]
                    self.rsi_loss = sum(-x for x in self.rsi_first if x < 0) / self.p["rsi_len"]
            else:
                n = self.p["rsi_len"]
                self.rsi_gain = (self.rsi_gain * (n - 1) + up) / n
                self.rsi_loss = (self.rsi_loss * (n - 1) + dn) / n
        self.last_close = close

    def _rsi(self):
        if self.rsi_gain is None:
            return None
        moved = self.rsi_gain + self.rsi_loss
        return 50.0 if moved == 0 else 100.0 * self.rsi_gain / moved

    def _zscore(self):
        n = self.p["band_len"]
        if len(self.closes) < n:
            return None
        seg = self.closes[-n:]
        mean = sum(seg) / n
        var = sum((x - mean) ** 2 for x in seg) / n
        sd = var ** 0.5
        return None if sd == 0 else (seg[-1] - mean) / sd

    def _trend_up(self):
        return self.gap is not None and self.gap > 0

    # -- sizing ----------------------------------------------------------
    def _slice_usdc(self, state, mult=1.0):
        p = self.p
        equity = state.equity
        size = int(equity * p["slice_frac"] * mult)
        depth = state.depth_at(SYMBOL)
        if depth:
            # depth is USDC raw units per hop; one hop here. cap is in quote units.
            depth_usdc = depth[0] / 1_000_000
            cap = int(depth_usdc * p["impact_cap_bps"] / 10_000 * 1_000_000)
            if cap < size:
                size = cap
        room = int(equity * p["max_exposure_frac"]) - state.value(
            SYMBOL, state.positions[SYMBOL].qty) if SYMBOL in state.positions else int(equity * p["max_exposure_frac"])
        if room < size:
            size = room
        if size > state.cash:
            size = state.cash
        return size

    # -- main decision ---------------------------------------------------
    def on_batch(self, state, batch):
        p = self.p
        fresh = False
        for bar in batch["bars"]:
            if bar["symbol"] == SYMBOL:
                self._push(float(bar["c"]))
                fresh = True
        if state.warming_up or not fresh:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []

        # drawdown stop: latch, flatten once, then never re-enter.
        if self.peak_equity is None:
            self.peak_equity = state.equity
        elif state.equity > self.peak_equity:
            self.peak_equity = state.equity
        if self.peak_equity and state.equity < self.peak_equity * (1 - p["dd_stop_pct"]):
            self.halted = True
        held = state.positions.get(SYMBOL)
        if self.halted:
            if held is not None:
                return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                         "max_slippage_bps": p["max_slip_bps"]}]
            return []

        seq = state.seq
        endgame = seq >= p["end_tighten_seq"]
        tp_bps = p["tp_bps"] // 2 if endgame else p["tp_bps"]

        # -- exits -------------------------------------------------------
        if held is not None:
            if seq >= p["end_flat_seq"]:
                return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                         "max_slippage_bps": p["max_slip_bps"]}]
            value = state.value(SYMBOL, held.qty)
            cost = held.cost
            z = self._zscore()
            bars_held = seq - self.entry_bar if self.entry_bar is not None else 0
            if self.peak_value is None or value > self.peak_value:
                self.peak_value = value
            exit_now = False
            if tp_bps and value * 10_000 >= cost * (10_000 + tp_bps):
                exit_now = True
            elif value * 10_000 <= cost * (10_000 - p["sl_bps"]):
                exit_now = True
            elif p["trail_bps"] and value * 10_000 <= self.peak_value * (10_000 - p["trail_bps"]):
                exit_now = True
            elif self.entry_mode == "mr" and z is not None and z >= p["mr_exit_z"]:
                exit_now = True
            elif self.entry_mode in ("trend", "pullback") and p["trend_on"] and self.gap is not None and self.gap < 0:
                exit_now = True
            elif self.entry_mode == "bo" and len(self.closes) > p["bo_exit_lookback"]:
                if close < min(self.closes[-1 - p["bo_exit_lookback"]:-1]):
                    exit_now = True
            elif p["exit_below_slow"] and self.entry_mode in ("trend", "pullback", "bo") and self.slow.value is not None and close < self.slow.value:
                exit_now = True
            elif bars_held >= p["max_hold"]:
                exit_now = True
            if exit_now:
                self.buys = 0
                self.entry_bar = None
                self.entry_mode = None
                self.last_buy_close = None
                self.peak_value = None
                return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                         "max_slippage_bps": p["max_slip_bps"]}]
            # pyramid while the signal is fresh and room remains
            if self.buys >= p["max_buys"]:
                return []
            # fall through to entry checks for an extra slice
        else:
            self.buys = 0
            self.entry_bar = None
            self.entry_mode = None
            self.last_buy_close = None
            self.peak_value = None

        # -- entries -----------------------------------------------------
        if self.buys >= p["max_buys"]:
            return []
        rsi = self._rsi()
        z = self._zscore()
        f = self.fast.value
        s = self.slow.value
        mode = None
        mult = 1.0
        if p["trend_on"] and self.gap is not None and self.prev_gap is not None:
            if self.prev_gap <= 0 < self.gap:
                mode = "trend"  # fresh EMA cross up
        if mode is None and p["pullback_on"] and self._trend_up() and f is not None and s is not None:
            # pullback to the fast EMA inside an uptrend, RSI not overheated
            if close < f and close > s and rsi is not None and rsi < 58:
                mode = "pullback"
        if mode is None and p["mr_on"] and z is not None and rsi is not None:
            if z <= p["z_entry"] and rsi <= p["rsi_entry"]:
                mode = "mr"
                mult = p["mr_slice_mult"]
        if mode is None and p["dip_on"] and len(self.closes) > p["dip_lookback"] + 3:
            dip_ret = (close / self.closes[-1 - p["dip_lookback"]] - 1.0) * 10_000
            turn = (not p["dip_turn_on"]) or (close > self.closes[-4])
            rsi_ok = rsi is None or rsi <= p["dip_rsi_max"]
            if dip_ret <= -p["dip_bps"] and turn and rsi_ok:
                if held is None:
                    mode = "dip"
                    mult = p["dip_slice_mult"]
                elif self.last_buy_close is not None and close <= self.last_buy_close * (
                        1 - p["dip_pyramid_step_bps"] / 10_000):
                    mode = "dip"
                    mult = p["dip_slice_mult"]
        if mode is None and p["bo_on"] and len(self.closes) > p["bo_lookback"]:
            if close > max(self.closes[-1 - p["bo_lookback"]:-1]):
                if (not p["bo_trend_gate"]) or self._trend_up():
                    if held is None:
                        mode = "bo"
                        mult = p["bo_slice_mult"]
        if mode is None and p["add_on"] and held is not None and self._trend_up():
            # add a slice into a winner: price above the last buy by ADD_STEP_BPS
            if self.last_buy_close is not None and close >= self.last_buy_close * (
                    1 + p["add_step_bps"] / 10_000):
                mode = "add"
                mult = 1.0
        if mode is None:
            return []
        size = self._slice_usdc(state, mult)
        if size < 1_000_000:  # min notional is 1 USDC
            return []
        if held is None:
            self.entry_bar = seq
            self.entry_mode = mode
        self.last_buy_close = close
        self.buys += 1
        return [{"side": "buy", "symbol": SYMBOL, "notional_quote_units": size,
                 "max_slippage_bps": p["max_slip_bps"]}]


_BOT = Strategy()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
