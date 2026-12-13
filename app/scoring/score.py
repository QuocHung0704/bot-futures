"""Chấm điểm tín hiệu theo bảng SPEC §5.2 (tổng 100) và xếp hạng.

Điểm con lấy từ `settings.scoring.points`. Nếu thiếu dữ liệu phái sinh (backtest không có
OI lịch sử) thì bỏ phần Phái sinh và quy về thang 100: điểm × 100 / (100 − weight).
"""

import math

import pandas as pd

from app.config import Settings
from app.storage.enums import Grade, Side
from app.strategies.base import Levels


def _true(x: object) -> bool:
    return bool(x) and not (isinstance(x, float) and math.isnan(x))


def score_signal(
    row: pd.Series, side: Side, levels: Levels, settings: Settings
) -> tuple[int, dict[str, float]]:
    """Trả về (điểm 0–100, điểm từng thành phần)."""
    p = settings.scoring.points
    s = side.value.lower()
    sign = 1 if side is Side.LONG else -1
    b: dict[str, float] = {}

    # Sức mạnh xu hướng 4H
    adx = row["4h_adx"]
    adx_pts = (
        p.trend_adx_strong
        if adx > p.adx_strong
        else (p.trend_adx_ok if adx >= settings.adx_min else 0)
    )
    b["trend"] = (
        p.trend_alignment * _true(row[f"4h_aligned_{s}"])
        + p.trend_ema_slope * _true(row[f"4h_slope_{s}"])
        + adx_pts
    )

    # Chất lượng vùng vào
    b["zone"] = (
        p.zone_ema * _true(row[f"1h_pb_ema_{s}"])
        + p.zone_fib * _true(row[f"1h_pb_fib_{s}"])
        + p.zone_structure * _true(row[f"1h_structure_{s}"])
    )

    # Động lượng trigger
    trig = (
        p.momentum_macd
        if _true(row[f"trig_macd_{s}"])
        else (p.momentum_engulfing_only if _true(row[f"trig_engulf_{s}"]) else 0)
    )
    b["momentum"] = p.momentum_rsi * _true(row[f"1h_rsi_pb_{s}"]) + trig

    # Volume
    vol, vol_sma = row["volume"], row["vol_sma"]
    vol_pts = 0
    if vol_sma and vol >= p.volume_strong_mult * vol_sma:
        vol_pts = p.volume_trigger_strong
    elif vol_sma and vol > vol_sma:
        vol_pts = p.volume_trigger_ok
    b["volume"] = vol_pts + p.volume_pullback_quiet * _true(row["1h_quiet_pullback"])

    # Phái sinh (có thể thiếu)
    oi_chg, funding = row.get("oi_change_4h_pct"), row.get("funding_rate")
    has_deriv = (
        oi_chg is not None and funding is not None and not (pd.isna(oi_chg) or pd.isna(funding))
    )
    if has_deriv:
        price_dir = sign * row["change_4h_pct"]
        oi_pts = p.deriv_oi if oi_chg > 0 and price_dir > 0 else 0
        f_pct = sign * funding * 100  # funding cùng chiều lệnh, %
        f_pts = (
            p.deriv_funding_low
            if f_pct < p.funding_low_pct
            else (p.deriv_funding_ok if f_pct < settings.anomaly.funding_extreme_pct else 0)
        )
        b["derivatives"] = oi_pts + f_pts

    # Đồng thuận thị trường
    rel = sign * (row["change_24h_pct"] - row["btc_change_24h_pct"])
    b["market"] = p.market_btc_trend * _true(row[f"btc_4h_trend_{s}"]) + (
        p.market_rel_strength * (rel > 0)
    )

    # Khoảng trống tới TP: swing 1H/4H nằm giữa entry và TP2 là vật cản
    obstacles = [
        x
        for x in (
            row[f"1h_swing_{'high' if sign > 0 else 'low'}"],
            row[f"4h_swing_{'high' if sign > 0 else 'low'}"],
        )  # fmt: skip
        if not pd.isna(x) and sign * (x - levels.entry_price) > 0
    ]
    nearest = min(obstacles, key=lambda x: abs(x - levels.entry_price)) if obstacles else None
    if nearest is None or sign * (nearest - levels.tp2) >= 0:
        b["room"] = p.room_clear
    elif sign * (nearest - levels.tp1) >= 0:
        b["room"] = p.room_after_tp1
    else:
        b["room"] = 0

    raw = sum(b.values())
    total = raw if has_deriv else raw * 100 / (100 - settings.scoring.derivatives_weight)
    return round(total), b


def grade_for(score: int, settings: Settings) -> Grade | None:
    """A (≥ grade_a_min), B (≥ 70), hoặc None (không gửi)."""
    if score >= settings.scoring.grade_a_min:
        return Grade.A
    if score >= settings.scoring.min_score.balanced:
        return Grade.B
    return None
