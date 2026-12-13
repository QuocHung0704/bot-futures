"""Chỉ báo kỹ thuật cơ bản (hàm thuần, dùng TA-Lib).

Mọi hàm nhận/trả pandas Series cùng index với đầu vào. Giá trị đầu chuỗi là NaN cho tới khi
đủ dữ liệu (warmup). Chỉ dùng dữ liệu tới chính nến đó → không nhìn trước tương lai.
"""

import numpy as np
import pandas as pd
import talib


def _arr(s: pd.Series) -> np.ndarray:
    return s.to_numpy(dtype="float64")


def ema(close: pd.Series, length: int) -> pd.Series:
    """EMA; giá trị đầu tiên (nến thứ `length`) là SMA của `length` nến đầu."""
    return pd.Series(talib.EMA(_arr(close), timeperiod=length), index=close.index)


def sma(s: pd.Series, length: int) -> pd.Series:
    return pd.Series(talib.SMA(_arr(s), timeperiod=length), index=s.index)


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    """RSI Wilder (0–100)."""
    return pd.Series(talib.RSI(_arr(close), timeperiod=length), index=close.index)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """MACD: cột `macd`, `macd_signal`, `macd_hist` (= macd − signal)."""
    m, s, h = talib.MACD(_arr(close), fastperiod=fast, slowperiod=slow, signalperiod=signal)
    return pd.DataFrame({"macd": m, "macd_signal": s, "macd_hist": h}, index=close.index)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    """Average True Range, làm mượt kiểu Wilder."""
    return pd.Series(
        talib.ATR(_arr(high), _arr(low), _arr(close), timeperiod=length), index=close.index
    )


def adx(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    """ADX Wilder — độ mạnh xu hướng (không phân biệt hướng)."""
    return pd.Series(
        talib.ADX(_arr(high), _arr(low), _arr(close), timeperiod=length), index=close.index
    )


def bollinger(close: pd.Series, length: int = 20, std: float = 2.0) -> pd.DataFrame:
    """Bollinger Bands: `bb_upper`, `bb_mid`, `bb_lower`, `bb_width` = (upper − lower) / mid.

    Độ lệch chuẩn dạng tổng thể (ddof=0) như TA-Lib.
    """
    up, mid, low = talib.BBANDS(_arr(close), timeperiod=length, nbdevup=std, nbdevdn=std)
    return pd.DataFrame(
        {"bb_upper": up, "bb_mid": mid, "bb_lower": low, "bb_width": (up - low) / mid},
        index=close.index,
    )


def volume_zscore(volume: pd.Series, window: int = 20) -> pd.Series:
    """(volume − trung bình N nến) / độ lệch chuẩn N nến, tính cả nến hiện tại (ddof=0)."""
    roll = volume.rolling(window, min_periods=window)
    std = roll.std(ddof=0)
    return (volume - roll.mean()) / std.replace(0, np.nan)


def slope(s: pd.Series, lookback: int = 1) -> pd.Series:
    """Độ dốc đơn giản: s − s[lookback nến trước]. Dương = đang tăng."""
    return s - s.shift(lookback)
