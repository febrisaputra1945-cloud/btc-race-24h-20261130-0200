# BTC Race 24h — Donchian-breakout trading bot

Entry for Make.fun competition `btc-race-24h-20261130-0200`
("Race a BTC trading bot live for 24 hours", $100 top-50, deadline
1 Dec 2026 04:48 WIB). Python 3.13, standard library only.

## Strategy

A **Donchian-breakout trend system** (causal, deterministic, no network,
no clock, no files, no randomness):

- **Entry:** buy the full equity (one slice) when the close makes a new
  **120-bar high**. The slice is capped so its own price impact stays under
  **20 bps** against the latest pool depth (a $1,000 buy moves this pool
  ~15 bps, so sizing against depth is what keeps a round trip affordable).
- **Exit:** sell the whole position when the close makes a new **120-bar
  low**, at a **150 bps stop-loss** vs cost, or in the last bars of the
  1,440-bar window (tighten from bar 1410, force-flat by bar 1435).
  No take-profit: the breakout exit lets multi-hour swings run.
- **Risk:** a hard halt stops new entries once equity has drawn down
  **4.5%** from its peak; `max_slippage_bps` is 100 (1%), so a fill more
  than 1% past the close it was decided on is refused (stop-loss and
  endgame exits re-trigger every bar; a plain breakout exit that is
  refused waits for the next exit trigger).
- One reply per batch, at most 16 orders, exactly one `seq` echo.

`main.py` also carries the other modes researched on the dev window —
EMA(12/48) trend cross, pullback, RSI/Bollinger mean reversion,
dip-recovery, add-on pyramiding — all **disabled by default** because
every one of them lost money or broke even on dev (numbers below).
Flip their flags in `PARAMS` to re-enable them.

## Key parameters (`main.py`, `PARAMS`)

| Parameter | Value | Meaning |
|---|---|---|
| `bo_lookback` / `bo_exit_lookback` | 120 / 120 | Donchian high/low lookback (bars) |
| `slice_frac` | 1.0 | full equity per buy |
| `impact_cap_bps` | 20 | own-impact cap vs latest pool depth |
| `sl_bps` | 150 | stop-loss vs position cost |
| `tp_bps` / `trail_bps` | 0 / 0 | off — breakout exit governs |
| `dd_stop_pct` | 0.045 | equity drawdown halt |
| `end_tighten_seq` / `end_flat_seq` | 1410 / 1435 | end-of-window flatten |
| `max_slip_bps` | 100 | 1% slippage cap |

## Results — dev window (1,440 bars, 28–29 Nov 2026)

Graded with a local replay harness built from the kit's own
`contracts/bars-protocol.ts` (exact integer fill model: 4 bps fee,
2 bps slippage, constant-product impact vs each bar's `o_depth`;
docker is unavailable in this environment, so `grade-local --driver docker`
could not be run — the harness reproduces the contract's formulas
verbatim and was validated against the baselines).

| Entry | Net PnL | Return | Trades | Max DD | Sharpe† |
|---|---|---|---|---|---|
| **This bot** | **+$7.38** | **+0.74%** | **6** | **1.13%** | **0.37** |
| hold-cash | $0.00 | 0.00% | 0 | 0.00% | 0.00 |
| buy-and-hold | −$2.77 | −0.28% | 1 | 2.58% | −0.03 |
| momentum | −$3.26 | −0.33% | 1 | 2.58% | −0.05 |
| adx-momentum | −$22.29 | −2.23% | 26 | 2.53% | −1.03 |
| rsi-bollinger | −$48.08 | −4.81% | 19 | 4.62% | −2.33 |
| ema-cross | −$86.30 | −8.63% | 58 | 9.09% | −3.74 |

Dev-window facts: BTC +16.9 bps net over the day; 1-min return std
6.84 bps; 354/1,440 bars flat (24.6%); only 17 bars moved more than
26 bps (a full-size round trip costs ~42 bps). All six baselines lose
money; this bot is the only one that clears the dev gate (PnL > $0).

† Sharpe as reported by the local harness is annualised (×√1440). The
official leaderboard convention is per-bar, NOT annualised — this bot's
per-bar Sharpe is ≈0.01 (rank-1 on the live board shows 0.1056).

Trade log (dev, fill-level prices): buy fill bar 259 $59,442.92 → sell fill 605 $59,271.24 (−$3.69);
buy fill 823 $58,973.83 → sell fill 1175 $59,750.73 (**+$12.32**); buy fill 1227 $60,219.81 →
sell fill 1351 $60,192.96 (−$1.26). Total +$7.37 (headline +$7.3752 before rounding). Fees $2.41. Per-6h equity blocks:
00–06h −40.6 bps, 06–12h +3.7 bps, 12–18h +157.9 bps, 18–24h −46.2 bps.

**Ceiling check.** A perfect-foresight dynamic program over the dev
window (all-in sizing) reaches +$55.94 in 7 round trips; with 1/8-step
fractional sizing it reaches **+$76.05** in 232 small trades — matching
the dev leaderboard ceiling of $76.80 (top 10 all $76.80, 383 trades).
That ceiling is foresight, not a causal strategy: with correctly aligned
returns, every short-horizon signal tested (CLV, bar body, 5/15-bar
momentum, z-score, EMA cross) has ~0 forward edge at 1–30 bars. The
only real causal structure is the hour-scale swings, which is what this
bot rides. **The $50 dev target was not reached** (best honest result
+$7.38 after ~500 tuned configurations); the $76.80 ceiling is not
causally attainable on this window as far as this research could show.

## Robustness — sub-windows (fresh $1,000 start, cold indicators)

Note: `dataset/samples/CBBTC.ndjson.gz` spans **only the dev window**
(43,147 two-second samples, first ts = window start, last ts = window
end), so no independent 24h window exists to walk forward on. Instead
the bot was re-run from a cold start on sub-windows of the dev day
(holds are truncated at each sub-window's end, so these are pessimistic):

| Window | PnL | Trades | Max DD |
|---|---|---|---|
| bars 0–360 (6h) | −$6.28 | 1 | 0.44% |
| bars 360–720 (6h) | −$6.99 | 2 | 0.70% |
| bars 720–1080 (6h) | +$4.10 | 1 | 0.84% |
| bars 1080–1440 (6h) | −$1.23 | 2 | 1.13% |
| bars 0–720 (12h) | −$3.69 | 2 | 0.57% |
| bars 720–1440 (12h) | +$1.03 | 4 | 1.13% |

No sub-window shows a catastrophic loss or a drawdown anywhere near the
25% guardrail (worst 1.13%). The full-day profit concentrates in a
single trade (the 12–18h rally); on a quieter race day the bot may
trade little or nothing, and on a trending day it rides the trend.
Neighbouring configurations: breakout (90,90) +$5.93, (180,120) +$6.76 —
but (120,60) is −$19.45 (12 trades): the exit lookback is fragile, and
shortening it flips the result. The shipped (120,120) configuration is
the verified one.

## Modes researched and rejected (dev PnL)

- EMA(12/48) cross, TP 150 / SL 100, $200 slices: **+$0.87** (24 trades)
- EMA cross + pullback + mean-reversion, defaults: **−$32.89** (174 trades)
- Dip-recovery (15-bar −40 bps + turn), best grid: **+$0.14** (21 trades)
- EMA cross + add-on pyramiding: **−$4.54** (32 trades)
- Breakout (120,120) + dip combined: **−$2.98**

## Tests

```
PYTHONPATH=vendor python3 -m unittest discover -s tests -v   # 23 tests, all pass
```

- `tests/test_bot.py` (7 tests): breakout entry/exit, no orders before
  120 bars of history, missing-bar tolerance, endgame flatten by bar
  1435, one reply per batch with `seq` echoed, order-shape validation,
  determinism over the dev window (two runs, identical order streams).
- `tests/test_makefun_bars.py` (16 tests): the kit SDK's own tests,
  copied unchanged, validating the vendored `vendor/makefun_bars.py`.
- Determinism was also verified end-to-end: two subprocess runs
  (`python3 -P -s main.py`) over the dev window produce byte-identical
  action logs and identical final cash ($1,007.3752).

## Grade locally

```bash
# with the kit's CLI (needs docker; unavailable in this VM):
node cli/makefun.mjs grade-local --kit . --bot <repo> --driver docker
# with the faithful replay harness used here (in /tmp/btcwork/replay.py,
# built from contracts/bars-protocol.ts):
python3 replay.py --bars <kit>/dataset/bars/CBBTC.ndjson.gz \
    --cmd "python3 -P -s main.py"
```

## Files

- `main.py` — entrypoint (strategy + protocol loop)
- `vendor/makefun_bars.py` — kit SDK, vendored unchanged
- `tests/test_bot.py`, `tests/test_makefun_bars.py` — tests
- `LICENSE` — MIT

## Risks / honest gaps

- The dev profit (+$7.38) rests on one rally trade; the race window is
  unseen and may be choppier — the bot may finish near $0 (still above
  the dev-gate threshold only if the race day trends).
- Only 3 round trips in 24h: few chances to recover from a bad entry.
- Full-size entries pay ~15 bps of own impact per side; if the race
  window's pool is much shallower, the 20 bps impact cap shrinks the
  slice automatically, but round-trip cost still rises.
- The 25% drawdown guardrail was never approached on dev (max 1.13%),
  but a sharp adverse gap after entry could in principle hit the
  150 bps stop only at the next bar's open.

## Make.fun Competition

[![make.fun � btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200)

[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/febrisaputra1945-cloud/btc-race-24h-20261130-0200/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard)

[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/febrisaputra1945-cloud/btc-race-24h-20261130-0200/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200)

Competition: https://make.fun/bounty/btc-race-24h-20261130-0200
