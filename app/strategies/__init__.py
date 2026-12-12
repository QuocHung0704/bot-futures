"""Mỗi setup một module (trend_pullback, breakout_retest, squeeze_breakout, chase).

Strategy là hàm thuần: nhận DataFrame + config, trả về signal hoặc None, không I/O.
Dùng chung cho backtest và live (SPEC §4)."""
