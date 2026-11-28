PAPPUS TITAN v3.0 — ADAPTIVE CORE
=================================
Build status: first QCS core prototype for platform compilation and forward testing.
Not a proven profitable strategy, not an auto-trader, and not a machine-learning model.

WHAT THIS BUILD CONTAINS
------------------------
1. Trend pullback engine: EMA stack + DMI/ADX direction + pullback/recovery.
2. Breakout engine: closed-candle close beyond a prior high/low + confluence score.
3. Range-edge reversal engine: low-ADX range + edge touch + candle rejection + RSI turn.
4. Two manually selected market profiles: regular market and IQ Option OTC.
5. Separate minimum confluence thresholds for regular and OTC profiles.
6. A/B labels from rule-based confluence points.
7. Extreme ATR expansion and entry-gap safeguards.
8. Closed-candle signal logic: calculations use the prior completed candle [1].

IMPORTANT INTERPRETATION
------------------------
- A/B grades are scores from fixed rules. They are NOT probabilities or promised win rates.
- The marker appears on the newly opened candle, because the setup is evaluated from the
  candle that just closed. The marker is a possible decision point, not a guarantee of fill.
- If the new candle has already moved materially, do not chase it. Wait for another setup.
- RANGE is no longer an automatic no-trade state: the range-reversal engine can qualify
  edge-rejection setups. A range label alone is not an entry.
- VOLATILITY BLOCK is reserved for an unusually large ATR expansion relative to its own
  20-bar average. It is not meant to block all normal volatility.
- The indicator does not enforce a 5-minute chart lock. It calculates on the timeframe
  selected by the user. Start validation on 5-minute charts to keep the test consistent.

INSTALLATION
------------
1. Keep v2.1 installed as a backup; add this as a separate new indicator first.
2. Copy the contents of PAPPUS_TITAN_v3_Core.txt into the IQ Option / Quadcode Script editor.
3. Compile. If there is an error, copy the exact compiler message and the line number.
4. Attach it to one chart at a time. The QCS script calculates the chart it is attached to;
   it does not automatically scan every pair.
5. Set Profile = 1 for a regular market chart. Set Profile = 2 only for an IQ Option OTC chart.
   This profile is a manual selector, not automatic OTC detection.
6. Leave both minimum scores at 65 and Grade A at 80 for the first test. Do not optimize
   these settings based on a handful of wins.
7. Keep WATCH markers off initially. Turn them on later only if you want earlier alerts.

HOW TO READ SIGNALS
-------------------
A CALL PB / B CALL PB : bullish trend pullback setup.
A PUT PB / B PUT PB   : bearish trend pullback setup.
A CALL BRK / B CALL BRK: bullish breakout setup.
A PUT BRK / B PUT BRK : bearish breakout setup.
A CALL RG / B CALL RG : bullish range-edge reversal setup.
A PUT RG / B PUT RG   : bearish range-edge reversal setup.
WATCH CALL / WATCH PUT: preparation only; not a confirmed entry.

ENTRY TIMING
------------
The engine uses the last completed candle. When a confirmed marker appears on the new
candle, it means the previous candle has completed and the current candle has opened.
It is designed to avoid using the still-forming candle's close/high/low for the signal.
However, platform refresh timing, spread, execution delay and price gaps can still affect
whether an entry is practical. Do not enter if the move has already run away.

BINARY OPTIONS, OTC AND CFD LIMITS
----------------------------------
The same directional setup engines can analyse regular and OTC chart candles, but they do
not magically make those price feeds equivalent. IQ Option's OTC quotes are platform-
specific; validate them separately using the actual OTC chart and results.

Binary options:
- The QCS script does not read the payout or set the expiry.
- On a 5-minute chart, compare one-bar (5-minute) and two-bar (10-minute) expiry as
  separate demo-test groups. Do not combine results.
- Record payout at the moment of entry. For a net payout fraction p, the break-even
  win rate before other costs is 1 / (1 + p). Example: p=0.80 gives 55.56%.
- This is a research comparison, not a claim that either expiry is optimal.

Margin / CFD:
- This build provides directional setup markers only. It does not place orders, size a
  position, attach a broker stop, or manage a live position.
- A CFD plan still needs an independently chosen stop, target, position size, spread and
  event-risk check before any order. Do not treat a binary expiry as a CFD holding period.

OTC:
- Select Profile 2 manually on the OTC chart.
- Do not validate OTC signals with an external EUR/USD or GBP/USD feed; use the actual
  platform OTC chart and quote history.
- Keep OTC results separate from regular-market results and separate by asset.
- The different OTC threshold is independently configurable, but the default is not
  evidence that OTC settings have been optimized.

WHAT THIS BUILD DOES NOT CLAIM TO DO
------------------------------------
- It does not scan a basket of currency pairs from one chart.
- It does not read account balance, payout, tournament standings or order status.
- It does not change expiry, place trades, or manage CFD orders.
- It does not have access to exchange order-book depth or institutional order flow.
- It does not calculate genuine VPIN, Hawkes processes or machine-learning predictions.
- It does not prove a 90%, 95% or any other live win rate.

VALIDATION PLAN
---------------
A. Compile test: confirm there are no errors and the indicator plots its three EMAs.
B. Signal audit: screenshot every signal and note profile, asset, timeframe, setup, grade,
   entry time, entry price, gap, and result.
C. Binary expiry test: record one-bar and two-bar expiries separately, with payout captured.
D. CFD paper test: record entry, stop, target, spread/slippage assumption, and R-multiple.
E. OTC test: keep every OTC pair separate from regular markets.
F. Out-of-sample discipline: do not change parameters during a test block. If settings are
   changed, begin a new test block. Reserve later observations for validation.
G. Review win rate together with expectancy, drawdown, losses in a row, and sample size.

Suggested pilot: collect at least 100 eligible observations for each setup/profile/expiry
combination before drawing even a preliminary conclusion. A larger, untouched validation
sample is still needed. A small sample is not proof of an edge.

TROUBLESHOOTING
---------------
- If compilation fails: send the exact first error and line number. Do not guess edits.
- If no signals appear: first confirm enough chart history is loaded, correct profile is
  selected, and the minimum score was not raised. Do not immediately lower every filter.
- If shapes are missing on mobile: test the same saved indicator on IQ Option web/desktop;
  Quadcode documentation notes platform/mobile limitations for some plot_shape visuals.
- If too many signals appear: do not increase the score until the current settings have
  enough observations to evaluate false positives.

RESEARCH BASIS
--------------
The QCS syntax and built-in series model follow Quadcode's official documentation and its
published indicator library examples for EMA, RSI and ADX/DMS. The validation approach
borrows from established trading-platform research workflows: MetaTrader 5 documents
multi-symbol testing, optimization and a separate forward-test segment; NinjaTrader
provides historical backtesting and documents walk-forward and Monte Carlo analysis.
These are testing practices, not endorsements or evidence that this particular indicator
is profitable.
