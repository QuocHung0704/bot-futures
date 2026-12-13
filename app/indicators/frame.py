"""Tính toàn bộ chỉ báo chuẩn cho một DataFrame nến, theo tham số trong config."""

import pandas as pd

from app.config import IndicatorsCfg
from app.indicators import core
from app.indicators.structure import swing_levels


def add_indicators(candles: pd.DataFrame, cfg: IndicatorsCfg) -> pd.DataFrame:
    """Trả về bản sao `candles` (cột open, high, low, close, volume) kèm cột chỉ báo.

    Cột thêm: ema{n} cho mỗi n trong cfg.ema (+ ema_fast/ema_mid/ema_slow), rsi,
    macd/macd_signal/macd_hist, adx, atr,
    bb_upper/bb_mid/bb_lower/bb_width, vol_sma, vol_z, swing_high/swing_low/
    prev_swing_high/prev_swing_low.
    """
    df = candles.copy()
    c, h, low, v = df["close"], df["high"], df["low"], df["volume"]
    for n in cfg.ema:
        df[f"ema{n}"] = core.ema(c, n)
    # Tên chung theo vị trí (nhanh/giữa/chậm) để strategy không phụ thuộc chu kỳ cụ thể —
    # cho phép chạy kiểm tra độ bền EMA89 → EMA80/EMA100 (SPEC §14).
    for name, n in zip(("ema_fast", "ema_mid", "ema_slow"), cfg.ema, strict=True):
        df[name] = df[f"ema{n}"]
    df["rsi"] = core.rsi(c, cfg.rsi)
    df = df.join(core.macd(c, *cfg.macd))
    df["adx"] = core.adx(h, low, c, cfg.adx)
    df["atr"] = core.atr(h, low, c, cfg.atr)
    df = df.join(core.bollinger(c, cfg.bb.length, cfg.bb.std))
    df["vol_sma"] = core.sma(v, cfg.volume_sma)
    df["vol_z"] = core.volume_zscore(v, cfg.volume_zscore_window)
    return df.join(swing_levels(h, low, cfg.swing_fractal))
