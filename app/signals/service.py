"""Lưu tín hiệu và sự kiện vào DB (lưu trước, gửi sau)."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.signals.lifecycle import TradeEvent, TradeState
from app.signals.state_machine import InvalidTransition, check_transition, is_terminal
from app.storage.enums import OPEN_STATES, EventType, Severity, Side, SignalState
from app.storage.models import Signal, SignalEvent
from app.strategies.base import Levels, SignalCandidate

S = SignalState
SEVERITY = {"cut": Severity.URGENT, "cancel": Severity.URGENT, "stop": Severity.HIGH}


def _d(x: float | None) -> Decimal | None:
    return None if x is None else Decimal(str(round(float(x), 12)))


async def is_blocked(
    s: AsyncSession, symbol: str, side: Side, now: datetime, settings: Settings
) -> bool:
    """Có lệnh cùng coin cùng hướng đang mở, hoặc tạo trong `cooldown_hours` gần nhất."""
    since = now - timedelta(hours=settings.filters.cooldown_hours)
    q = select(Signal.id).where(
        Signal.symbol == symbol,
        Signal.side == side.value,
        or_(Signal.state.in_([st.value for st in OPEN_STATES]), Signal.created_at > since),
    )
    return (await s.execute(q.limit(1))).first() is not None


async def create_signal(s: AsyncSession, c: SignalCandidate) -> int:
    L = c.levels
    sig = Signal(
        symbol=c.symbol,
        side=c.side.value,
        setup=c.setup.value,
        mode=c.mode.value,
        is_chase=False,
        score=c.score,
        grade=c.grade.value,
        entry_low=_d(L.entry_low),
        entry_high=_d(L.entry_high),
        entry_price=_d(L.entry_price),
        sl=_d(L.sl),
        current_sl=_d(L.sl),
        tp1=_d(L.tp1),
        tp2=_d(L.tp2),
        tp3=_d(L.tp3),
        invalidation_level=_d(L.invalidation_level),
        structure_level=_d(L.structure_level),
        risk_pct=_d(c.risk_pct),
        state=S.PENDING.value,
        reasons=c.reasons | {"score_breakdown": c.score_breakdown, "atr_1h": c.atr},
        created_at=c.signal_time,
        expires_at=c.expires_at,
    )
    s.add(sig)
    await s.flush()
    s.add(SignalEvent(signal_id=sig.id, type=EventType.STATE_CHANGE.value,
                      severity=Severity.INFO.value, to_state=S.PENDING.value,
                      price=_d(L.entry_price), created_at=c.signal_time))  # fmt: skip
    return sig.id


async def record_event(
    s: AsyncSession,
    signal_id: int,
    ev: TradeEvent,
    trade: TradeState,
    when: datetime,
    funding_marks: int = 0,
) -> None:
    """Ghi một chuyển trạng thái: kiểm tra hợp lệ, cập nhật cột của signal, thêm event.

    Khoá dòng signal và đối chiếu trạng thái trong DB với `ev.from_state` → sự kiện cũ hoặc
    xử lý trùng không thể ghi đè lên lệnh đã chuyển trạng thái/đã đóng.
    """
    check_transition(ev.from_state, ev.to_state)
    current = (
        await s.execute(select(Signal.state).where(Signal.id == signal_id).with_for_update())
    ).scalar_one()
    if current != ev.from_state.value:
        raise InvalidTransition(
            f"Signal #{signal_id} đang {current}, không áp dụng được {ev.from_state.value} "
            f"→ {ev.to_state.value}"
        )
    values: dict[str, Any] = {"state": ev.to_state.value, "current_sl": _d(trade.stop)}
    if ev.kind == "fill":
        values["filled_at"] = when
    elif ev.kind == "tp1":
        values["tp1_hit_at"] = when
    elif ev.kind == "tp2":
        values["tp2_hit_at"] = when
    payload: dict[str, Any] = {"kind": ev.kind, "fraction": ev.fraction}
    r_now = None
    if trade.fill is not None:
        gross, fees, funding = trade.costs_r(funding_marks)
        r_now = gross - fees - funding
        payload["fill"] = trade.fill
    if is_terminal(ev.to_state):
        values |= {"closed_at": when, "exit_price": _d(ev.price), "result_r": _d(r_now or 0.0)}
    await s.execute(update(Signal).where(Signal.id == signal_id).values(**values))
    s.add(SignalEvent(
        signal_id=signal_id, type=EventType.STATE_CHANGE.value,
        severity=SEVERITY.get(ev.kind, Severity.INFO).value,
        from_state=ev.from_state.value, to_state=ev.to_state.value,
        price=_d(ev.price), r_at_event=_d(r_now), payload=payload, created_at=when,
    ))  # fmt: skip


async def open_signals(s: AsyncSession) -> list[Signal]:
    q = select(Signal).where(Signal.state.in_([st.value for st in OPEN_STATES]))
    return list((await s.execute(q.order_by(Signal.id))).scalars())


async def signal_events(s: AsyncSession, signal_id: int) -> list[SignalEvent]:
    q = select(SignalEvent).where(SignalEvent.signal_id == signal_id).order_by(SignalEvent.id)
    return list((await s.execute(q)).scalars())


async def set_message_id(s: AsyncSession, signal_id: int, message_id: int) -> None:
    await s.execute(
        update(Signal).where(and_(Signal.id == signal_id, Signal.telegram_message_id.is_(None)))
        .values(telegram_message_id=message_id)
    )  # fmt: skip


def levels_of(sig: Signal) -> Levels:
    f = lambda x: None if x is None else float(x)  # noqa: E731
    return Levels(
        entry_price=f(sig.entry_price), entry_low=f(sig.entry_low), entry_high=f(sig.entry_high),
        sl=f(sig.sl), tp1=f(sig.tp1), tp2=f(sig.tp2), tp3=f(sig.tp3),
        invalidation_level=f(sig.invalidation_level),
        structure_level=f(sig.structure_level or sig.invalidation_level),
    )  # fmt: skip


def restore_trade(
    sig: Signal, events: list[SignalEvent], settings: Settings, slippage_pct: float
) -> TradeState:
    """Dựng lại TradeState từ DB sau khi khởi động lại (phát lại các event đã ghi)."""
    st = TradeState(Side(sig.side), levels_of(sig), settings, sig.expires_at, slippage_pct)
    for ev in events:
        p = ev.payload or {}
        kind = p.get("kind")
        if kind == "fill":
            st.fill = float(p.get("fill", ev.price))
        elif kind in ("tp1", "tp2") and ev.price is not None:
            st.exits.append((float(p.get("fraction", 0.0)), float(ev.price)))
            st.remaining -= float(p.get("fraction", 0.0))
            st.stage = 1 if kind == "tp1" else 2
    st.state = S(sig.state)
    if sig.current_sl is not None:
        st.stop = float(sig.current_sl)
    return st
