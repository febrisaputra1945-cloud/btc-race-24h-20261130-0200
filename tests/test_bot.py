"""Unit + protocol tests for the btc-race bot (stdlib unittest, no network).

Run from the repository root:
    PYTHONPATH=vendor python3 -m unittest discover -s tests -v
The vendored SDK's own tests (tests/test_makefun_bars.py, copied unchanged
from the kit) run the same way.
"""
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))

import makefun_bars  # noqa: E402
import main as bot  # noqa: E402

KIT_BARS = ("/home/hatch/workspace/autonomous-bounty-agent/"
            "btc-race-24h-20261130-0200-kit/dataset/bars/CBBTC.ndjson.gz")

PX = 59_000_00_000  # $59,000.00 at price_scale 5 (x1e5 per USDC -> 5_900_000_000)


def hello():
    return {
        "type": "hello", "protocol": makefun_bars.PROTOCOL, "seed": "1",
        "symbols": [{"symbol": "CBBTC",
                     "mint": "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij",
                     "price_scale": 5, "qty_scale": 8}],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": str(1_000_000_000)},
        "bar_interval": "1m", "first_close_ms": 1_795_902_540_000,
        "caps": {"max_open_positions": 1, "max_orders_per_bar": 16,
                 "max_weight_bps": 10000, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 4, "slippage_bps": 2,
                 "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
    }


def bar(seq, px, t0=1_795_902_540_000):
    return {"symbol": "CBBTC", "t": t0 + (seq + 1) * 60_000,
            "o": str(px), "h": str(px), "l": str(px), "c": str(px),
            "v": None, "o_depth": ["650000000000"],
            "c_depth": ["650000000000"]}


def batch(seq, bars, account=None):
    return {"type": "batch", "seq": seq,
            "t": 1_795_902_540_000 + (seq + 1) * 60_000,
            "bars": bars, "fills": [],
            "account": account or {"cash_quote_units": "1000000000",
                                   "positions": [],
                                   "equity_quote_units": "1000000000"}}


def drive(prices, params=None):
    """Feed closes through a fresh Strategy with a minimal account simulator
    (fills at the bar's close, no fees): returns the list of order lists."""
    strat = bot.Strategy(params)
    state = makefun_bars.BarsState(hello())
    out = []
    cash = 1_000_000_000
    qty = 0
    cost = 0
    for seq, px in enumerate(prices):
        pos = []
        if qty:
            pos.append({"symbol": "CBBTC", "qty": str(qty),
                        "cost_quote_units": str(cost)})
        equity = cash + (qty * px * 1_000_000 // 10 ** 13 if qty else 0)
        b = batch(seq, [bar(seq, px)], account={
            "cash_quote_units": str(cash), "positions": pos,
            "equity_quote_units": str(equity)})
        state.apply_batch(b)
        orders = strat.on_batch(state, b)
        out.append(orders)
        for o in orders:
            if o["side"] == "buy":
                spend = int(o["notional_quote_units"])
                q = spend * 10 ** 7 // px
                cash -= spend
                qty += q
                cost += spend
            else:
                q = int(o["qty"])
                cash += q * px * 1_000_000 // 10 ** 13
                if qty:
                    cost = cost * (qty - q) // qty
                qty -= q
    return out


class TestBreakout(unittest.TestCase):
    def test_no_orders_before_history(self):
        orders = drive([PX] * 120)
        self.assertTrue(all(o == [] for o in orders))

    def test_breakout_entry_then_breakdown_exit(self):
        # 120 flat bars, then a rising staircase (new 120-bar high each bar),
        # then a falling staircase below the 120-bar low.
        prices = [PX] * 120
        prices += [PX + i * 2_000_000 for i in range(1, 31)]   # +$20/bar
        prices += [PX + 60_000_000 - i * 2_000_000 for i in range(1, 61)]
        orders = drive(prices)
        buys = [(i, o) for i, o in enumerate(orders) if o and o[0]["side"] == "buy"]
        sells = [(i, o) for i, o in enumerate(orders) if o and o[0]["side"] == "sell"]
        self.assertEqual(len(buys), 1, "one breakout buy")
        self.assertEqual(buys[0][0], 120, "buys on the first new 120-bar high")
        self.assertEqual(len(sells), 1, "one breakdown sell")
        self.assertGreater(sells[0][0], buys[0][0])
        # full-size single slice, slippage cap 100 bps
        self.assertEqual(buys[0][1][0]["notional_quote_units"], 1_000_000_000)
        self.assertEqual(buys[0][1][0]["max_slippage_bps"], 100)

    def test_missing_bar_is_tolerated(self):
        strat = bot.Strategy()
        state = makefun_bars.BarsState(hello())
        b = batch(0, [])
        state.apply_batch(b)
        self.assertEqual(strat.on_batch(state, b), [])

    def test_endgame_flattens(self):
        # rise for 120 bars to enter, then flat to the end of the window.
        prices = [PX] * 120 + [PX + i * 2_000_000 for i in range(1, 31)]
        prices += [PX + 60_000_000] * (1440 - len(prices))
        orders = drive(prices)
        sells = [(i, o) for i, o in enumerate(orders)
                 if o and o[0]["side"] == "sell"]
        self.assertTrue(sells, "a sell must happen by the end of the window")
        self.assertLessEqual(sells[0][0], 1435, "flattened by bar 1435")
        self.assertTrue(all(o == [] for o in orders[1436:]),
                        "no orders after the flatten")


class TestProtocol(unittest.TestCase):
    def test_run_replies_one_per_batch_seq_echoed(self):
        lines = [json.dumps(hello())]
        for seq in range(5):
            lines.append(json.dumps(batch(seq, [bar(seq, PX)])))
        lines.append(json.dumps({"type": "done", "seq": 5, "reason": "end_of_data",
                                 "account": {"cash_quote_units": "1000000000",
                                             "positions": [],
                                             "equity_quote_units": "1000000000"}}))
        inp = io.BytesIO(("\n".join(lines) + "\n").encode())
        out = io.StringIO()
        makefun_bars.run(bot.on_batch, input=inp, output=out)
        replies = [json.loads(x) for x in out.getvalue().strip().split("\n")]
        self.assertEqual(len(replies), 5)
        for seq, r in enumerate(replies):
            self.assertEqual(r, {"type": "reply", "seq": seq, "orders": []})

    def test_order_shape_validates(self):
        strat = bot.Strategy()
        state = makefun_bars.BarsState(hello())
        for seq, px in enumerate([PX] * 120 + [PX + 2_000_000] * 3):
            b = batch(seq, [bar(seq, px)])
            state.apply_batch(b)
            orders = strat.on_batch(state, b)
            # to_orders raises OrderError on any protocol violation
            checked = state.to_orders(orders)
            self.assertLessEqual(len(checked), 16)
            for o in checked:
                self.assertIn(o["side"], ("buy", "sell"))
                self.assertTrue(0 <= o["max_slippage_bps"] <= 10_000)


class TestDeterminism(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(KIT_BARS), "kit dev bars not present")
    def test_dev_window_two_runs_identical(self):
        import gzip
        bars = []
        with gzip.open(KIT_BARS, "rt") as f:
            for line in f:
                b = json.loads(line)
                bars.append({"symbol": "CBBTC", "t": int(b["t"]),
                             "o": str(b["o"]), "h": str(b["h"]),
                             "l": str(b["l"]), "c": str(b["c"]), "v": None,
                             "o_depth": b["o_depth"], "c_depth": b["c_depth"]})

        def run_once():
            strat = bot.Strategy()
            state = makefun_bars.BarsState(hello())
            log = []
            for seq, b in enumerate(bars):
                bb = batch(seq, [b])
                state.apply_batch(bb)
                log.append(strat.on_batch(state, bb))
            return log

        self.assertEqual(run_once(), run_once())


if __name__ == "__main__":
    unittest.main()
