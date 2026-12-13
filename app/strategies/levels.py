"""Tính entry / SL / TP / mức vô hiệu theo SPEC §6 (hàm thuần)."""

from app.config import Settings
from app.storage.enums import Mode, Side
from app.strategies.base import Levels


def compute_levels(
    side: Side, entry: float, swing: float, atr: float, settings: Settings
) -> tuple[Levels | None, str | None]:
    """Trả về (Levels, None) hoặc (None, lý do loại).

    - Vùng entry: entry ± zone_atr × ATR(1H).
    - SL: sau swing 1H gần nhất ± buffer × ATR (balanced 0.3, high_winrate 0.5);
      high_winrate: SL tối thiểu 2 ATR; mọi chế độ: tối đa max_sl_atr (3) ATR → quá thì loại.
    - TP theo bội số R của chế độ; mức vô hiệu = swing 1H tạo setup.
    """
    if atr <= 0 or swing != swing:  # NaN
        return None, "thiếu ATR/swing"
    sign = 1 if side is Side.LONG else -1
    if sign * (entry - swing) <= 0:
        return None, "giá đã phá swing tạo setup"

    sl = swing - sign * settings.sl_buffer_atr * atr
    dist = abs(entry - sl)
    if settings.mode is Mode.HIGH_WINRATE:
        min_dist = settings.sl.min_atr_high_winrate * atr
        if dist < min_dist:
            dist = min_dist
            sl = entry - sign * dist
    if dist > settings.filters.max_sl_atr * atr:
        return None, f"SL quá xa ({dist / atr:.2f} ATR > {settings.filters.max_sl_atr})"

    tp = settings.tp_profile
    zone = settings.entry.zone_atr * atr
    return (
        Levels(
            entry_price=entry,
            entry_low=entry - zone,
            entry_high=entry + zone,
            sl=sl,
            tp1=entry + sign * tp.tp1_r * dist,
            tp2=entry + sign * tp.tp2_r * dist,
            tp3=entry + sign * tp.tp3_r * dist if tp.tp3_r else None,
            invalidation_level=swing,
            structure_level=swing,
        ),
        None,
    )


def reward_risk(levels: Levels, target: float) -> float:
    return abs(target - levels.entry_price) / levels.risk
