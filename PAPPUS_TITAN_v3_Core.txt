instrument {
    name = "PAPPUS TITAN v3.0 Adaptive Core",
    short_name = "TITAN v3 CORE",
    overlay = true
}

-- PAPPUS TITAN v3.0
-- Multi-strategy signal core for regular markets and IQ Option OTC charts.
-- Signals are calculated from the last completed candle [1] and plotted on
-- the newly opened candle. This is an indicator, not an auto-trading bot.

input_group {
    "1. Market Profile",
    market_profile = input(1, "Profile: 1 Regular / 2 IQ Option OTC", input.integer, 1, 2, 1),
    regular_min_score = input(65, "Regular minimum score", input.integer, 50, 90, 1),
    otc_min_score = input(65, "OTC minimum score", input.integer, 50, 90, 1),
    grade_a_score = input(80, "Grade A score threshold", input.integer, 65, 95, 1)
}

input_group {
    "2. Trend and Momentum",
    ema_fast_len = input(8, "Fast EMA", input.integer, 2, 30, 1),
    ema_pull_len = input(21, "Pullback EMA", input.integer, 5, 60, 1),
    ema_mid_len = input(50, "Mid EMA", input.integer, 10, 120, 1),
    ema_slow_len = input(200, "Macro EMA", input.integer, 50, 300, 1),
    rsi_len = input(14, "RSI length", input.integer, 5, 30, 1),
    di_len = input(14, "DMI length", input.integer, 5, 30, 1),
    adx_smooth = input(14, "ADX smoothing", input.integer, 5, 30, 1),
    trend_adx_min = input(18, "Trend ADX minimum", input.integer, 10, 40, 1),
    range_adx_max = input(19, "Range ADX maximum", input.integer, 8, 30, 1)
}

input_group {
    "3. Setup Geometry",
    atr_len = input(14, "ATR length", input.integer, 5, 40, 1),
    breakout_len = input(20, "Breakout lookback", input.integer, 5, 80, 1),
    range_len = input(20, "Range lookback", input.integer, 8, 80, 1),
    pullback_touch_atr = input(0.35, "Pullback touch tolerance (ATR)", input.double, 0.05, 1.0, 0.05),
    range_touch_atr = input(0.25, "Range edge tolerance (ATR)", input.double, 0.05, 1.0, 0.05),
    range_width_atr = input(8.0, "Maximum range width (ATR)", input.double, 2.0, 15.0, 0.5),
    min_body_ratio = input(0.35, "Minimum candle body/range", input.double, 0.15, 0.80, 0.05),
    min_entry_gap_atr = input(0.45, "Maximum entry gap (ATR)", input.double, 0.10, 1.50, 0.05),
    volatility_spike_multiple = input(2.8, "Extreme volatility block (ATR multiple)", input.double, 1.5, 5.0, 0.1)
}

input_group {
    "4. Display",
    show_signals = input(true, "Show confirmed signals", input.boolean),
    show_emas = input(true, "Show EMA structure", input.boolean),
    show_watch = input(false, "Show WATCH markers", input.boolean)
}

-- Core averages and volatility.
ema_fast = ema(close, ema_fast_len)
ema_pull = ema(close, ema_pull_len)
ema_mid = ema(close, ema_mid_len)
ema_slow = ema(close, ema_slow_len)
atr_value = rma(tr, atr_len)
atr_average = sma(atr_value, 20)

-- DMI / ADX, using the same Wilder-style construction as the published
-- Quadcode Script ADX/DMS library example.
up_move = change(high)
down_move = -change(low)
plus_dm = iff(up_move > down_move and nz(up_move) > 0, up_move, 0)
minus_dm = iff(down_move > up_move and nz(down_move) > 0, down_move, 0)
dmi_atr = rma(tr, di_len)
plus_di = 100 * rma(plus_dm / max(dmi_atr, 0.000001), di_len)
minus_di = 100 * rma(minus_dm / max(dmi_atr, 0.000001), di_len)
adx_value = 100 * rma(abs(plus_di - minus_di) / max(plus_di + minus_di, 0.000001), adx_smooth)

-- RSI calculated explicitly to avoid relying on a platform-specific alias.
rsi_delta = close - close[1]
rsi_up = rma(max(rsi_delta, 0), rsi_len)
rsi_down = rma(max(-rsi_delta, 0), rsi_len)
rsi_value = 100 - (100 / (1 + rsi_up / max(rsi_down, 0.000001)))

-- Candle anatomy and closed-candle references.
candle_range = max(high - low, atr_value * 0.01)
body_ratio = abs(close - open) / candle_range
lower_wick_ratio = (min(open, close) - low) / candle_range
upper_wick_ratio = (high - max(open, close)) / candle_range

body_ratio_1 = body_ratio[1]
lower_wick_ratio_1 = lower_wick_ratio[1]
upper_wick_ratio_1 = upper_wick_ratio[1]

-- Use [1] for the last completed candle. The current candle's open is used
-- only for the entry-gap check; no current-candle close/high/low is used.
bull_stack = ema_fast[1] > ema_pull[1] and ema_pull[1] > ema_mid[1] and ema_mid[1] > ema_slow[1]
bear_stack = ema_fast[1] < ema_pull[1] and ema_pull[1] < ema_mid[1] and ema_mid[1] < ema_slow[1]
bull_slope = ema_pull[1] > ema_pull[2] and ema_fast[1] > ema_fast[2]
bear_slope = ema_pull[1] < ema_pull[2] and ema_fast[1] < ema_fast[2]
bull_di = plus_di[1] > minus_di[1]
bear_di = minus_di[1] > plus_di[1]
trend_strength_ok = adx_value[1] >= trend_adx_min

-- Common execution-quality gates. These are intentionally limited so that
-- ordinary ranges are not automatically blocked from range-reversal setups.
selected_min_score = iff(market_profile == 2, otc_min_score, regular_min_score)
volatility_block = atr_average[1] > 0 and atr_value[1] > atr_average[1] * volatility_spike_multiple
entry_gap_ok = atr_value[1] > 0 and abs(open - close[1]) <= atr_value[1] * min_entry_gap_atr

-- STRATEGY 1: TREND PULLBACK.
pull_touch_call = low[1] <= ema_pull[1] + atr_value[1] * pullback_touch_atr and close[1] > ema_fast[1]
pull_touch_put = high[1] >= ema_pull[1] - atr_value[1] * pullback_touch_atr and close[1] < ema_fast[1]
pull_call_setup = bull_stack and bull_di and trend_strength_ok and pull_touch_call and close[1] > open[1]
pull_put_setup = bear_stack and bear_di and trend_strength_ok and pull_touch_put and close[1] < open[1]

pull_call_score =
    iff(bull_stack, 25, 0) +
    iff(bull_slope, 10, 0) +
    iff(bull_di, 15, 0) +
    iff(trend_strength_ok, 15, 0) +
    iff(pull_touch_call, 20, 0) +
    iff(body_ratio_1 >= min_body_ratio, 10, 0) +
    iff(rsi_value[1] > 48 and rsi_value[1] < 75, 5, 0)

pull_put_score =
    iff(bear_stack, 25, 0) +
    iff(bear_slope, 10, 0) +
    iff(bear_di, 15, 0) +
    iff(trend_strength_ok, 15, 0) +
    iff(pull_touch_put, 20, 0) +
    iff(body_ratio_1 >= min_body_ratio, 10, 0) +
    iff(rsi_value[1] < 52 and rsi_value[1] > 25, 5, 0)

-- STRATEGY 2: BREAKOUT. The reference high/low excludes the signal candle.
prior_resistance = highest(high, breakout_len)[2]
prior_support = lowest(low, breakout_len)[2]
bull_break = close[1] > prior_resistance and close[2] <= prior_resistance[1]
bear_break = close[1] < prior_support and close[2] >= prior_support[1]
break_call_setup = bull_break and close[1] > open[1]
break_put_setup = bear_break and close[1] < open[1]

break_call_score =
    iff(bull_stack, 20, 0) +
    iff(bull_slope, 5, 0) +
    iff(bull_di, 15, 0) +
    iff(trend_strength_ok, 15, 0) +
    iff(bull_break, 20, 0) +
    iff(body_ratio_1 >= 0.45, 15, 0) +
    iff(rsi_value[1] > 55 and rsi_value[1] < 82, 10, 0)

break_put_score =
    iff(bear_stack, 20, 0) +
    iff(bear_slope, 5, 0) +
    iff(bear_di, 15, 0) +
    iff(trend_strength_ok, 15, 0) +
    iff(bear_break, 20, 0) +
    iff(body_ratio_1 >= 0.45, 15, 0) +
    iff(rsi_value[1] < 45 and rsi_value[1] > 18, 10, 0)

-- STRATEGY 3: RANGE EDGE REVERSAL. A range is a strategy mode, not an
-- automatic NO-TRADE state. It still requires a tested edge and rejection.
range_high = highest(high, range_len)[2]
range_low = lowest(low, range_len)[2]
range_width = range_high - range_low
range_regime = adx_value[1] <= range_adx_max and range_width <= atr_value[1] * range_width_atr
range_touch_call = low[1] <= range_low + atr_value[1] * range_touch_atr
range_touch_put = high[1] >= range_high - atr_value[1] * range_touch_atr
rsi_turn_up = rsi_value[1] > rsi_value[2] and rsi_value[1] < 55
rsi_turn_down = rsi_value[1] < rsi_value[2] and rsi_value[1] > 45
close_upper_half = close[1] > (high[1] + low[1]) / 2
close_lower_half = close[1] < (high[1] + low[1]) / 2
range_call_setup = range_regime and range_touch_call and close[1] > open[1]
range_put_setup = range_regime and range_touch_put and close[1] < open[1]

range_call_score =
    iff(range_regime, 20, 0) +
    iff(range_touch_call, 25, 0) +
    iff(close[1] > open[1], 10, 0) +
    iff(lower_wick_ratio_1 >= 0.30, 15, 0) +
    iff(rsi_turn_up, 15, 0) +
    iff(close_upper_half, 15, 0)

range_put_score =
    iff(range_regime, 20, 0) +
    iff(range_touch_put, 25, 0) +
    iff(close[1] < open[1], 10, 0) +
    iff(upper_wick_ratio_1 >= 0.30, 15, 0) +
    iff(rsi_turn_down, 15, 0) +
    iff(close_lower_half, 15, 0)

-- One event per setup transition. Scores are confluence points, NOT win
-- probabilities. A signal is withheld after an extreme ATR expansion or
-- an excessive gap into the new candle.
pull_call_fire = pull_call_setup and not pull_call_setup[1] and pull_call_score >= selected_min_score and not volatility_block and entry_gap_ok
pull_put_fire = pull_put_setup and not pull_put_setup[1] and pull_put_score >= selected_min_score and not volatility_block and entry_gap_ok
break_call_fire = break_call_setup and not break_call_setup[1] and break_call_score >= selected_min_score and not volatility_block and entry_gap_ok
break_put_fire = break_put_setup and not break_put_setup[1] and break_put_score >= selected_min_score and not volatility_block and entry_gap_ok
range_call_fire = range_call_setup and not range_call_setup[1] and range_call_score >= selected_min_score and not volatility_block and entry_gap_ok
range_put_fire = range_put_setup and not range_put_setup[1] and range_put_score >= selected_min_score and not volatility_block and entry_gap_ok

-- Optional WATCH markers are deliberately separate from confirmed markers.
watch_call = show_watch and not volatility_block and entry_gap_ok and (pull_call_setup or break_call_setup or range_call_setup) and not (pull_call_fire or break_call_fire or range_call_fire)
watch_put = show_watch and not volatility_block and entry_gap_ok and (pull_put_setup or break_put_setup or range_put_setup) and not (pull_put_fire or break_put_fire or range_put_fire)

-- Signal grades: A = score >= grade_a_score; B = selected minimum <= score < A.
call_pb_a = show_signals and pull_call_fire and pull_call_score >= grade_a_score
call_pb_b = show_signals and pull_call_fire and pull_call_score < grade_a_score
put_pb_a = show_signals and pull_put_fire and pull_put_score >= grade_a_score
put_pb_b = show_signals and pull_put_fire and pull_put_score < grade_a_score
call_br_a = show_signals and break_call_fire and break_call_score >= grade_a_score
call_br_b = show_signals and break_call_fire and break_call_score < grade_a_score
put_br_a = show_signals and break_put_fire and break_put_score >= grade_a_score
put_br_b = show_signals and break_put_fire and break_put_score < grade_a_score
call_rg_a = show_signals and range_call_fire and range_call_score >= grade_a_score
call_rg_b = show_signals and range_call_fire and range_call_score < grade_a_score
put_rg_a = show_signals and range_put_fire and range_put_score >= grade_a_score
put_rg_b = show_signals and range_put_fire and range_put_score < grade_a_score

-- Chart structure. Only the three main averages are shown to keep the chart readable.
if show_emas then
    plot(ema_pull, "EMA 21", "#00BCD4", 2)
    plot(ema_mid, "EMA 50", "#FFC107", 2)
    plot(ema_slow, "EMA 200", "#FFFFFF", 2)
end

-- Confirmed trend-pullback markers.
plot_shape(call_pb_a, "A CALL PB", shape_style.triangleup, shape_size.large, "#00E676", shape_location.belowbar, 0, "A CALL PB", "#FFFFFF")
plot_shape(call_pb_b, "B CALL PB", shape_style.triangleup, shape_size.normal, "#66BB6A", shape_location.belowbar, 0, "B CALL PB", "#FFFFFF")
plot_shape(put_pb_a, "A PUT PB", shape_style.triangledown, shape_size.large, "#FF1744", shape_location.abovebar, 0, "A PUT PB", "#FFFFFF")
plot_shape(put_pb_b, "B PUT PB", shape_style.triangledown, shape_size.normal, "#EF9A9A", shape_location.abovebar, 0, "B PUT PB", "#FFFFFF")

-- Confirmed breakout markers.
plot_shape(call_br_a, "A CALL BRK", shape_style.triangleup, shape_size.large, "#00E5FF", shape_location.belowbar, 0, "A CALL BRK", "#FFFFFF")
plot_shape(call_br_b, "B CALL BRK", shape_style.triangleup, shape_size.normal, "#80DEEA", shape_location.belowbar, 0, "B CALL BRK", "#FFFFFF")
plot_shape(put_br_a, "A PUT BRK", shape_style.triangledown, shape_size.large, "#D500F9", shape_location.abovebar, 0, "A PUT BRK", "#FFFFFF")
plot_shape(put_br_b, "B PUT BRK", shape_style.triangledown, shape_size.normal, "#CE93D8", shape_location.abovebar, 0, "B PUT BRK", "#FFFFFF")

-- Confirmed range-reversal markers.
plot_shape(call_rg_a, "A CALL RANGE", shape_style.diamond, shape_size.large, "#76FF03", shape_location.belowbar, 0, "A CALL RG", "#FFFFFF")
plot_shape(call_rg_b, "B CALL RANGE", shape_style.diamond, shape_size.normal, "#AED581", shape_location.belowbar, 0, "B CALL RG", "#FFFFFF")
plot_shape(put_rg_a, "A PUT RANGE", shape_style.diamond, shape_size.large, "#FF6D00", shape_location.abovebar, 0, "A PUT RG", "#FFFFFF")
plot_shape(put_rg_b, "B PUT RANGE", shape_style.diamond, shape_size.normal, "#FFAB91", shape_location.abovebar, 0, "B PUT RG", "#FFFFFF")

-- WATCH is a preparation marker only; it is never a confirmed trade instruction.
plot_shape(watch_call and not watch_call[1], "WATCH CALL", shape_style.circle, shape_size.small, "#FFD54F", shape_location.belowbar, 0, "WATCH CALL", "#222222")
plot_shape(watch_put and not watch_put[1], "WATCH PUT", shape_style.circle, shape_size.small, "#FFD54F", shape_location.abovebar, 0, "WATCH PUT", "#222222")
