"""Signal Engine + gom nến theo mốc: chạy khi nến 15m đóng (SPEC §12).

Mỗi mốc 15m: chờ nến của các cặp đang theo dõi về đủ (tối đa `live.batch_wait_s` giây,
để BTC luôn có nến cùng mốc) → với từng cặp: dựng context → Position Monitor xét trước →
strategy `evaluate(only_last=True)` → chặn trùng/cooldown → LƯU DB → thông báo.
"""

import asyncio
from collections.abc import Callable

import pandas as pd
from loguru import logger

from app.config import Settings
from app.live.market import MarketState
from app.notify import Notifier
from app.signals import service
from app.signals.monitor import PositionMonitor
from app.storage.db import session_scope
from app.strategies.trend_pullback import build_context, evaluate

BTC = "BTCUSDT"


class SignalEngine:
    def __init__(
        self,
        settings_fn: Callable[[], Settings],
        market: MarketState,
        monitor: PositionMonitor,
        notifier: Notifier,
    ) -> None:
        self.settings_fn = settings_fn  # đọc lại mỗi mốc → /settings áp dụng ngay
        self.market = market
        self.monitor = monitor
        self.notifier = notifier
        self.universe: set[str] = set()
        self.paused = False
        self.last_run: pd.Timestamp | None = None
        self._pending: dict[pd.Timestamp, set[str]] = {}
        self._tasks: set[asyncio.Task] = set()  # giữ tham chiếu để task không bị dọn rác

    def set_universe(self, symbols: list[str]) -> None:
        self.universe = set(symbols)

    async def on_candle(self, symbol: str, close_time: pd.Timestamp, expected: int) -> None:
        """Một cặp vừa có nến đóng lúc `close_time`; mốc đủ cặp (hoặc hết giờ chờ) thì xử lý."""
        first = close_time not in self._pending
        batch = self._pending.setdefault(close_time, set())
        batch.add(symbol)
        if first:
            task = asyncio.create_task(self._run_batch(close_time, expected))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _run_batch(self, close_time: pd.Timestamp, expected: int) -> None:
        wait = self.settings_fn().live.batch_wait_s
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while len(self._pending[close_time]) < expected and loop.time() < deadline:
            await asyncio.sleep(0.25)
        symbols = sorted(self._pending.pop(close_time))
        await self.run_period(close_time, symbols)

    async def run_period(self, close_time: pd.Timestamp, symbols: list[str]) -> int:
        settings = self.settings_fn()
        if BTC not in self.market.symbols():
            logger.warning("Chưa có dữ liệu BTC, bỏ qua mốc {}", close_time)
            return 0
        btc = self.market.frames(BTC)
        created = 0
        for sym in symbols:
            try:
                ctx = await asyncio.to_thread(build_context, self.market.frames(sym), settings, btc)
                await self.monitor.on_bar(sym, ctx)  # mức vô hiệu / cắt lệnh xét trước
                if self.paused or sym not in self.universe:
                    continue
                cands = await asyncio.to_thread(evaluate, ctx, sym, settings, True)
                for c in cands:
                    async with session_scope() as s:
                        if await service.is_blocked(s, sym, c.side, c.signal_time, settings):
                            continue
                        signal_id = await service.create_signal(s, c)
                    self.monitor.add(signal_id, c)
                    await self.notifier.signal_created(signal_id, c)
                    created += 1
            except Exception:  # noqa: BLE001 — một cặp lỗi không dừng cả mốc
                logger.exception("Signal engine lỗi ở {}", sym)
        self.last_run = close_time
        logger.info(
            "Signal engine {:%H:%M} UTC: xét {} cặp, {} tín hiệu mới, {} lệnh đang mở",
            close_time, len(symbols), created, len(self.monitor.trades),
        )  # fmt: skip
        return created
