"""Cấu trúc giá: swing high/low (fractal), HH-HL, Fibonacci, nến engulfing.

Swing fractal k nến: đỉnh tại nến i nếu high[i] cao hơn k nến bên trái và không thấp hơn
k nến bên phải. Đỉnh này chỉ BIẾT ĐƯỢC sau khi nến i+k đóng → mọi cột `*_swing_*` ở đây
đều đã dịch k nến (giá trị xuất hiện từ nến i+k), nên không nhìn trước tương lai.
"""

import pandas as pd

from app.storage.enums import Side


def _pivots(s: pd.Series, k: int, high: bool) -> pd.Series:
    """Giá trị pivot tại chính nến pivot (CHƯA dịch — có dùng k nến tương lai; chỉ dùng nội bộ)."""
    left = s.shift(1).rolling(k, min_periods=k)
    right = s[::-1].shift(1).rolling(k, min_periods=k)
    if high:
        is_pivot = (s > left.max()) & (s >= right.max()[::-1])
    else:
        is_pivot = (s < left.min()) & (s <= right.min()[::-1])
    return s.where(is_pivot)


def confirmed_pivots(s: pd.Series, k: int, high: bool) -> pd.Series:
    """Pivot đặt tại nến XÁC NHẬN (i + k); NaN ở các nến khác."""
    return _pivots(s, k, high).shift(k)


def swing_levels(high: pd.Series, low: pd.Series, k: int = 3) -> pd.DataFrame:
    """Mức swing gần nhất đã xác nhận tại mỗi nến.

    Cột: `swing_high`, `swing_low` (gần nhất), `prev_swing_high`, `prev_swing_low` (trước đó).
    """
    out = {}
    for name, series, is_high in (("high", high, True), ("low", low, False)):
        conf = confirmed_pivots(series, k, is_high)
        points = conf.dropna()
        out[f"swing_{name}"] = conf.ffill()
        out[f"prev_swing_{name}"] = points.shift(1).reindex(conf.index).ffill()
    return pd.DataFrame(out, index=high.index)


def structure_intact(swings: pd.DataFrame, side: Side | str) -> pd.Series:
    """Cấu trúc còn nguyên.

    LONG: đỉnh sau cao hơn (HH) và đáy sau cao hơn (HL). SHORT: LH và LL.
    """
    if Side(side) is Side.LONG:
        return (swings["swing_high"] > swings["prev_swing_high"]) & (
            swings["swing_low"] > swings["prev_swing_low"]
        )
    return (swings["swing_high"] < swings["prev_swing_high"]) & (
        swings["swing_low"] < swings["prev_swing_low"]
    )


def fib_zone(
    swing_low: pd.Series | float,
    swing_high: pd.Series | float,
    side: Side | str,
    levels: tuple[float, float] = (0.5, 0.618),
) -> tuple[pd.Series | float, pd.Series | float]:
    """Vùng Fibonacci retracement (zone_low, zone_high).

    LONG: hồi xuống từ đỉnh → mức = high − r × (high − low).
    SHORT: hồi lên từ đáy → mức = low + r × (high − low).
    """
    rng = swing_high - swing_low
    a, b = levels
    if Side(side) is Side.LONG:
        return swing_high - b * rng, swing_high - a * rng
    return swing_low + a * rng, swing_low + b * rng


def engulfing(open_: pd.Series, close: pd.Series, side: Side | str) -> pd.Series:
    """Nến nhấn chìm theo hướng `side`: thân nến hiện tại bao trùm thân nến trước, ngược màu."""
    prev_open, prev_close = open_.shift(1), close.shift(1)
    if Side(side) is Side.LONG:
        return (
            (prev_close < prev_open)
            & (close > open_)
            & (open_ <= prev_close)
            & (close >= prev_open)
        )
    return (prev_close > prev_open) & (close < open_) & (open_ >= prev_close) & (close <= prev_open)
