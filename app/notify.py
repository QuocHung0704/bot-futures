"""Kênh thông báo: engine/monitor gọi qua interface này (log hoặc Telegram)."""

from typing import Protocol

from loguru import logger

from app.signals.lifecycle import TradeEvent
from app.strategies.base import SignalCandidate


class Notifier(Protocol):
    async def signal_created(self, signal_id: int, c: SignalCandidate) -> None: ...

    async def signal_event(
        self, signal_id: int, symbol: str, side: str, ev: TradeEvent, r: float | None
    ) -> None: ...

    async def system_alert(self, text: str, urgent: bool = False) -> None: ...

    async def report(self, text: str) -> None: ...


class LogNotifier:
    """Chỉ ghi log (dùng khi chưa có Telegram, hoặc trong test)."""

    async def signal_created(self, signal_id: int, c: SignalCandidate) -> None:
        L = c.levels
        logger.info(
            "TÍN HIỆU #{} {} {} {} điểm {} | entry {:.6g} SL {:.6g} TP1 {:.6g} TP2 {:.6g}",
            signal_id, c.side.value, c.symbol, c.setup.value, c.score,
            L.entry_price, L.sl, L.tp1, L.tp2,
        )  # fmt: skip

    async def signal_event(
        self, signal_id: int, symbol: str, side: str, ev: TradeEvent, r: float | None
    ) -> None:
        r_txt = "" if r is None else f" | {r:+.2f}R"
        logger.info(
            "#{} {} {}: {} → {} ({}) giá {:.6g}{}",
            signal_id, symbol, side, ev.from_state.value, ev.to_state.value, ev.kind,
            ev.price, r_txt,
        )  # fmt: skip

    async def system_alert(self, text: str, urgent: bool = False) -> None:
        (logger.error if urgent else logger.warning)("Cảnh báo hệ thống: {}", text)

    async def report(self, text: str) -> None:
        logger.info("Báo cáo:\n{}", text)
