"""Bộ lọc bắt buộc SPEC §5.1 — trượt một điều kiện là bỏ tín hiệu.

Hàm nhận một dòng context (pd.Series, xem `strategies.trend_pullback.build_context`).
Các bộ lọc cần trạng thái bên ngoài do nơi gọi xử lý:
- #1 volume 24h + spread: chỉ quét cặp trong universe (live: bảng symbols; backtest:
  universe_snapshots của tháng).
- #7 trùng lệnh / cooldown: `cooldown_ok` (live: Redis/DB; backtest: engine).
"""

from datetime import datetime, timedelta

import pandas as pd

from app.config import Settings
from app.storage.enums import Mode, Side
from app.strategies.base import Levels
from app.strategies.levels import reward_risk


def check_filters(
    row: pd.Series,
    side: Side,
    levels: Levels,
    settings: Settings,
    in_news_blackout: bool = False,
) -> list[str]:
    """Danh sách lý do bị loại; rỗng = qua mọi bộ lọc."""
    s = side.value.lower()
    fails: list[str] = []

    # #2 ADX 4H đủ mạnh
    if not row["4h_adx"] >= settings.adx_min:
        fails.append(f"ADX 4H {row['4h_adx']:.1f} < {settings.adx_min:g}")
    # #3 cùng hướng xu hướng 4H; high_winrate: thêm 1D và BTC cùng xu hướng
    if not row[f"4h_trend_{s}"]:
        fails.append("ngược xu hướng 4H")
    if settings.mode is Mode.HIGH_WINRATE:
        if not row[f"1d_trend_{s}"]:
            fails.append("ngược xu hướng 1D")
        if not row[f"btc_4h_trend_{s}"]:
            fails.append("BTC không cùng xu hướng")
    # #4 BTC không đi ngược mạnh trong 1h
    btc = row["btc_change_1h_pct"]
    limit = settings.filters.btc_max_against_1h_pct
    if (side is Side.LONG and btc < -limit) or (side is Side.SHORT and btc > limit):
        fails.append(f"BTC 1h {btc:+.2f}% ngược chiều")
    # #5 tin vĩ mô
    if in_news_blackout:
        fails.append("trong khung giờ tin vĩ mô")
    # #6 R:R tới TP2 (khoảng cách SL ≤ max ATR đã kiểm ở compute_levels)
    max_cost = settings.filters.max_cost_r
    if max_cost is not None:
        cost = estimated_cost_r(levels, settings)
        if cost > max_cost:
            fails.append(f"chi phí ước tính {cost:.2f}R > {max_cost}R")
    rr = reward_risk(levels, levels.tp2)
    if rr < settings.min_rr_tp2 - 1e-9:
        fails.append(f"R:R TP2 {rr:.2f} < {settings.min_rr_tp2:g}")
    return fails


def estimated_cost_r(levels: Levels, settings: Settings) -> float:
    """Chi phí khứ hồi ước tính theo R: (2 × phí taker + 2 × trượt giá)% × entry / 1R."""
    pct = 2 * settings.costs.taker_pct + 2 * settings.costs.slippage_pct[0]
    return pct / 100 * levels.entry_price / levels.risk


def cooldown_ok(last_signal_time: datetime | None, now: datetime, settings: Settings) -> bool:
    """#7: không có tín hiệu cùng coin, cùng hướng trong `cooldown_hours` gần nhất."""
    if last_signal_time is None:
        return True
    return now - last_signal_time >= timedelta(hours=settings.filters.cooldown_hours)
