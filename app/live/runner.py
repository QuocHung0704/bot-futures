"""Ghép các thành phần chạy thật: WebSocket → MarketState → Signal Engine / Position Monitor."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from loguru import logger

from app import runtime_settings
from app.bot.formatter import price_decimals
from app.charts.render import render_chart
from app.config import Settings
from app.data.exchange import create_exchange
from app.data.stream import BinanceStream, ClosedKline
from app.data.timeframes import tf_delta, utcnow
from app.data.universe import refresh_live_universe
from app.live.market import MarketState
from app.live.watchdog import Watchdog
from app.notify import Notifier
from app.signals.engine import BTC, SignalEngine
from app.signals.monitor import PositionMonitor
from app.signals.stats import signals_frame, stats_lines
from app.storage import repositories as repo
from app.storage.db import session_scope
from app.storage.enums import Timeframe
from app.strategies.base import Levels


class LiveApp:
    def __init__(self, settings: Settings, notifier: Notifier) -> None:
        self.base_settings = settings  # từ config/.env
        self.settings = settings  # = base + cài đặt runtime (/settings)
        self.runtime: dict[str, Any] = {}
        self.notifier = notifier
        self.started_at: datetime = utcnow()
        self.ex = create_exchange()
        self.market = MarketState(settings, self.ex)
        self.monitor = PositionMonitor(settings, notifier)
        self.engine = SignalEngine(lambda: self.settings, self.market, self.monitor, notifier)
        self.stream: BinanceStream | None = None
        self.watchdog = Watchdog(self)

    async def _universe(self) -> list[str]:
        async with session_scope() as s:
            symbols = await repo.universe_symbols(s)
        return symbols or await refresh_live_universe(self.ex)

    def _watch_list(self) -> list[str]:
        return sorted(self.engine.universe | {BTC} | self.monitor.symbols())

    # --- cài đặt runtime ------------------------------------------------------
    def _apply_runtime(self) -> None:
        self.settings = runtime_settings.apply(self.base_settings, self.runtime)
        self.engine.paused = bool(self.runtime.get("paused", False))
        self.monitor.settings = self.settings  # lệnh MỚI dùng chế độ/TP mới

    async def set_runtime(self, key: str, value: Any) -> None:
        """Đổi một cài đặt (lưu DB trước) và áp dụng ngay cho mốc nến tiếp theo."""
        async with session_scope() as s:
            await runtime_settings.save(s, key, value)
        self.runtime[key] = value
        self._apply_runtime()
        logger.info("Cài đặt runtime: {} = {}", key, value)

    def decimals(self, symbol: str, price: float) -> int:
        """Số chữ số thập phân hiển thị giá theo tick size của sàn."""
        m = (getattr(self.ex, "markets_by_id", None) or {}).get(symbol)
        tick = None
        if m:
            m = m[0] if isinstance(m, list) else m
            tick = (m.get("precision") or {}).get("price")
        return price_decimals(price, tick)

    async def chart_png(
        self, symbol: str, tf: Timeframe = Timeframe.H1, levels: Levels | None = None,
        title: str | None = None,
    ) -> bytes | None:  # fmt: skip
        """Ảnh chart từ nến trong RAM (hoặc DB nếu cặp không được theo dõi)."""
        if symbol in self.market.symbols():
            candles = self.market.frames(symbol)[tf]
        else:
            async with session_scope() as s:
                start = utcnow() - tf_delta(tf) * 400
                candles = await repo.load_candles(s, symbol, tf, start=start)
        if candles.empty:
            return None
        return await asyncio.to_thread(
            render_chart, candles, title or f"{symbol} · {tf.value.upper()}",
            self.settings.indicators.ema, levels,
        )  # fmt: skip

    async def start(self) -> None:
        async with session_scope() as s:
            self.runtime = await runtime_settings.load(s)
        self._apply_runtime()
        await self.ex.load_markets()
        await self.monitor.load()
        self.engine.set_universe(await self._universe())
        await self.market.load(self._watch_list())
        live = self.settings.live
        self.stream = BinanceStream(
            self.market.symbols(), self.on_kline, self.monitor.on_marks, self.on_reconnect,
            url=live.ws_url, max_backoff=live.ws_max_backoff_s, silence_s=live.ws_silence_s,
        )  # fmt: skip
        self.stream.start()
        logger.info(
            "Live: theo dõi {} cặp ({} trong universe), {} lệnh đang mở",
            len(self.market.symbols()), len(self.engine.universe), len(self.monitor.trades),
        )  # fmt: skip

    async def refresh_universe(self) -> None:
        """Gọi hằng ngày sau khi cập nhật bảng symbols: đổi danh sách quét + WebSocket."""
        self.engine.set_universe(await self._universe())
        watch = self._watch_list()
        await self.market.load(watch)
        self.market.drop([s for s in self.market.symbols() if s not in watch])
        if self.stream:
            self.stream.set_symbols(self.market.symbols())

    async def on_kline(self, k: ClosedKline) -> None:
        if k.interval != Timeframe.M15.value:
            return
        await self.market.add_closed_15m(k.symbol, k.as_row())
        close_time = k.open_time + tf_delta(Timeframe.M15)
        expected = len(self.stream.symbols) if self.stream else 1
        await self.engine.on_candle(k.symbol, close_time, expected)

    async def on_reconnect(self) -> None:
        await self.notifier.system_alert("WebSocket vừa kết nối lại — đang bù nến thiếu")
        await self.market.backfill_all()

    async def daily_report(self, now: datetime | None = None) -> None:
        """Báo cáo tín hiệu và kết quả paper của NGÀY HÔM TRƯỚC (theo giờ Việt Nam)."""
        tz = ZoneInfo(self.settings.tz_display)
        today = (now or utcnow()).astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(days=1)
        df = await signals_frame(start.astimezone(UTC), today.astimezone(UTC))
        lines = [
            f"📊 <b>Báo cáo ngày {start:%d/%m/%Y}</b>",
            *stats_lines(df, self.settings.risk.risk_pct),
            f"Lệnh đang mở: {len(self.monitor.trades)}",
        ]
        if self.settings.bot.paper_mode:
            lines.append("🧪 Kết quả paper trading.")
        await self.notifier.report("\n".join(lines))

    async def stop(self) -> None:
        if self.stream:
            await self.stream.stop()
        await self.ex.close()

    def status(self) -> dict:
        s = self.stream
        last = self.market.last_open_time(BTC)
        return {
            "uptime": utcnow() - self.started_at,
            "ws_connected": bool(s and s.connected),
            "symbols": len(self.market.symbols()),
            "universe": len(self.engine.universe),
            "open_trades": len(self.monitor.trades),
            "last_candle_close": None if last is None else last + pd.Timedelta(minutes=15),
            "paused": self.engine.paused,
        }
