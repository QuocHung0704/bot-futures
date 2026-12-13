"""Kiểu dữ liệu chung cho mọi setup."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.storage.enums import Grade, Mode, Setup, Side


@dataclass(frozen=True)
class Levels:
    """Kế hoạch giá của một lệnh (SPEC §6)."""

    entry_price: float  # giá đóng nến trigger
    entry_low: float
    entry_high: float
    sl: float
    tp1: float
    tp2: float
    tp3: float | None
    invalidation_level: float  # nến 15m đóng qua mức này → HỦY / CẮT LỆNH (SPEC §8)
    structure_level: float  # swing 1H tạo nên setup

    @property
    def risk(self) -> float:
        """1R = |entry − SL|."""
        return abs(self.entry_price - self.sl)


@dataclass(frozen=True)
class SignalCandidate:
    """Đầu ra của strategy: một tín hiệu đã qua bộ lọc và đủ điểm. Chưa lưu DB."""

    symbol: str
    side: Side
    setup: Setup
    mode: Mode
    signal_time: datetime  # lúc nến trigger 15m ĐÓNG
    expires_at: datetime
    levels: Levels
    atr: float  # ATR(1H) lúc tạo tín hiệu
    risk_pct: float
    score: int
    grade: Grade
    score_breakdown: dict[str, float] = field(default_factory=dict)
    reasons: dict[str, Any] = field(default_factory=dict)


def position_size(equity: float, risk_pct: float, entry: float, sl: float) -> float:
    """Khối lượng coin: qty = equity × risk% / |entry − SL| (đòn bẩy là kết quả, SPEC §6)."""
    return equity * risk_pct / 100 / abs(entry - sl)
