"""Position Monitor (paper): theo dõi lệnh PENDING/ACTIVE bằng lõi `TradeState`.

- Mark price (mỗi giây) → khớp lệnh, SL, TP (SPEC §16: theo mark price).
- Nến 15m/1H đóng → hết hạn, huỷ khi phá mức vô hiệu, cắt khi phá cấu trúc, trailing.
  Gọi TRƯỚC signal engine ở mỗi mốc nến (SPEC §8).
- Mọi chuyển trạng thái: ghi DB trước → gửi thông báo.
"""

from dataclasses import dataclass
from datetime import datetime

import pandas as pd
from loguru import logger

from app.config import Settings
from app.data.timeframes import tf_delta, utcnow
from app.notify import Notifier
from app.signals import service
from app.signals.lifecycle import TradeEvent, TradeState
from app.storage.db import session_scope
from app.storage.enums import Side, Timeframe
from app.strategies.base import SignalCandidate

NS_8H = 8 * 3600 * 10**9


@dataclass
class OpenTrade:
    signal_id: int
    symbol: str
    side: Side
    state: TradeState
    fill_time: datetime | None = None


def funding_marks(fill_time: datetime | None, now: datetime) -> int:
    if fill_time is None:
        return 0
    return int(pd.Timestamp(now).value // NS_8H - pd.Timestamp(fill_time).value // NS_8H)


class PositionMonitor:
    def __init__(self, settings: Settings, notifier: Notifier) -> None:
        self.settings = settings
        self.notifier = notifier
        self.slippage = settings.costs.slippage_pct[0]
        self.trades: dict[int, OpenTrade] = {}
        self.marks: dict[str, float] = {}

    def symbols(self) -> set[str]:
        return {t.symbol for t in self.trades.values()}

    async def load(self) -> None:
        """Nạp lại lệnh đang mở từ DB (khởi động lại không mất trạng thái)."""
        async with session_scope() as s:
            for sig in await service.open_signals(s):
                events = await service.signal_events(s, sig.id)
                st = service.restore_trade(sig, events, self.settings, self.slippage)
                self.trades[sig.id] = OpenTrade(
                    sig.id, sig.symbol, Side(sig.side), st, sig.filled_at
                )
        if self.trades:
            logger.info("Position Monitor: nạp lại {} lệnh đang mở", len(self.trades))

    def add(self, signal_id: int, c: SignalCandidate) -> None:
        st = TradeState(c.side, c.levels, self.settings, c.expires_at, self.slippage)
        self.trades[signal_id] = OpenTrade(signal_id, c.symbol, c.side, st)

    async def _apply(self, trade: OpenTrade, events: list[TradeEvent], when: datetime) -> None:
        for ev in events:
            if ev.kind == "fill":
                trade.fill_time = when
            marks = funding_marks(trade.fill_time, when)
            async with session_scope() as s:  # lưu trước
                await service.record_event(s, trade.signal_id, ev, trade.state, when, marks)
            r = None
            if trade.state.fill is not None:
                g, f, fu = trade.state.costs_r(marks)
                r = g - f - fu if not trade.state.is_open else trade.state.current_r(ev.price)
            await self.notifier.signal_event(trade.signal_id, trade.symbol, trade.side.value, ev, r)
        if not trade.state.is_open:
            self.trades.pop(trade.signal_id, None)

    async def on_marks(self, prices: dict[str, float]) -> None:
        self.marks.update(prices)
        now = utcnow()
        for trade in list(self.trades.values()):
            p = prices.get(trade.symbol)
            if p is None:
                continue
            events = trade.state.on_prices(p, p, p, now)
            if events:
                await self._apply(trade, events, now)

    async def on_bar(self, symbol: str, ctx: pd.DataFrame) -> None:
        """Nến 15m của `symbol` vừa đóng; `ctx` = context của strategy (dòng cuối = nến này)."""
        trades = [t for t in self.trades.values() if t.symbol == symbol]
        if not trades or ctx.empty:
            return
        row, prev = ctx.iloc[-1], ctx.iloc[-2] if len(ctx) > 1 else None
        close_time = (row["open_time"] + tf_delta(Timeframe.M15)).to_pydatetime()
        k = self.settings.indicators.swing_fractal
        for trade in trades:
            st = trade.state
            new_swing = None
            col = "swing_low_15m" if trade.side is Side.LONG else "swing_high_15m"
            if prev is not None and trade.fill_time is not None:
                pivot_time = row["open_time"] - k * tf_delta(Timeframe.M15)
                fill_bar = pd.Timestamp(trade.fill_time).floor("15min")
                if row[col] == row[col] and row[col] != prev[col] and pivot_time > fill_bar:
                    new_swing = float(row[col])
            events = st.on_close_15m(
                float(row["close"]), close_time, float(row["1h_ema_fast"]), new_swing
            )
            hour_close = pd.Timestamp(close_time).minute == 0
            if st.is_open and hour_close:
                events += st.on_close_1h(float(row["1h_close"]), float(row["1h_ema_fast"]),
                                         float(row["1h_ema_mid"]), float(row["close"]))  # fmt: skip
            if events:
                await self._apply(trade, events, close_time)

    def current_r(self, signal_id: int) -> float | None:
        t = self.trades.get(signal_id)
        if t is None or t.state.fill is None or t.symbol not in self.marks:
            return None
        return t.state.current_r(self.marks[t.symbol])
