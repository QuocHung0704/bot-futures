"""Enum dùng chung cho config, models và nghiệp vụ.

Lưu trong DB dạng text + CHECK constraint (dễ thêm giá trị bằng Alembic hơn native enum).
"""

from enum import StrEnum


class Mode(StrEnum):
    BALANCED = "balanced"
    HIGH_WINRATE = "high_winrate"


class Side(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class Grade(StrEnum):
    A = "A"
    B = "B"


class Timeframe(StrEnum):
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"


class Setup(StrEnum):
    TREND_PULLBACK = "trend_pullback"
    BREAKOUT_RETEST = "breakout_retest"
    SQUEEZE_BREAKOUT = "squeeze_breakout"
    CHASE = "chase"


class SignalState(StrEnum):
    """Vòng đời tín hiệu (SPEC §7)."""

    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    TP1_HIT = "TP1_HIT"
    TP2_HIT = "TP2_HIT"
    CLOSED = "CLOSED"
    STOPPED = "STOPPED"
    CANCELLED = "CANCELLED"
    CUT = "CUT"
    EXPIRED = "EXPIRED"


OPEN_STATES: frozenset[SignalState] = frozenset(
    {SignalState.PENDING, SignalState.ACTIVE, SignalState.TP1_HIT, SignalState.TP2_HIT}
)
TERMINAL_STATES: frozenset[SignalState] = frozenset(SignalState) - OPEN_STATES


class Severity(StrEnum):
    """Mức độ cảnh báo (SPEC §9). URGENT bỏ qua cooldown/anti-spam."""

    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class EventType(StrEnum):
    """Loại sự kiện ghi vào signal_events."""

    STATE_CHANGE = "state_change"
    STRUCTURE_BREAK = "structure_break"
    SHOCK_CANDLE = "shock_candle"
    VOLUME_SPIKE = "volume_spike"
    BTC_MOVE = "btc_move"
    OI_DROP = "oi_drop"
    FUNDING_EXTREME = "funding_extreme"
    DIVERGENCE = "divergence"
    LIQUIDITY = "liquidity"
    NEWS_IMPACT = "news_impact"
    USER_ACTION = "user_action"  # bấm "Đã cắt" / "Giữ lệnh"
    REMINDER = "reminder"


class NewsKind(StrEnum):
    SCHEDULED = "scheduled"
    BREAKING = "breaking"


class SymbolStatus(StrEnum):
    ACTIVE = "active"
    DELISTED = "delisted"
