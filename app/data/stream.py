"""WebSocket realtime Binance USD-M: kline 15m của universe + mark price toàn thị trường.

- Một kết nối combined stream; chỉ phát nến khi Binance đánh dấu đã đóng (`k.x = true`).
- Mất kết nối → tự kết nối lại (chờ tăng dần 1s → 60s) và báo `on_reconnect` để nơi dùng bù
  nến thiếu bằng REST.
- Watchdog: mark price về mỗi giây → `silence_s` giây không có tin nào thì coi như kết nối hỏng
  (kết nối vẫn mở nhưng im lặng) và kết nối lại.
- Đổi danh sách cặp (universe đổi) bằng `set_symbols` → kết nối lại với danh sách mới.
Hàm parse là hàm thuần để test.
"""

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd
import websockets
from loguru import logger

from app.data.timeframes import utcnow

WS_URL = "wss://fstream.binance.com/market/stream"
MARK_STREAM = "!markPrice@arr@1s"


@dataclass(frozen=True)
class ClosedKline:
    symbol: str
    interval: str
    open_time: pd.Timestamp
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    trade_count: float = float("nan")
    taker_buy_volume: float = float("nan")

    def as_row(self) -> dict[str, Any]:
        return {
            "open_time": self.open_time,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "quote_volume": self.quote_volume,
            "trade_count": self.trade_count,
            "taker_buy_volume": self.taker_buy_volume,
        }


def parse_message(raw: str | bytes) -> ClosedKline | dict[str, float] | None:
    """Tin nhắn combined stream → nến đã đóng, dict mark price {symbol: giá}, hoặc None."""
    msg = json.loads(raw)
    data = msg.get("data", msg)
    if isinstance(data, list):  # !markPrice@arr
        return {d["s"]: float(d["p"]) for d in data if d.get("e") == "markPriceUpdate"}
    if data.get("e") == "kline":
        k = data["k"]
        if not k.get("x"):
            return None  # nến còn đang chạy
        return ClosedKline(
            symbol=k["s"],
            interval=k["i"],
            open_time=pd.Timestamp(int(k["t"]), unit="ms", tz="UTC"),
            open=float(k["o"]),
            high=float(k["h"]),
            low=float(k["l"]),
            close=float(k["c"]),
            volume=float(k["v"]),
            quote_volume=float(k["q"]),
            trade_count=float(k.get("n", "nan")),
            taker_buy_volume=float(k.get("V", "nan")),
        )
    return None


def stream_names(symbols: list[str], interval: str = "15m") -> list[str]:
    return [f"{s.lower()}@kline_{interval}" for s in sorted(set(symbols))] + [MARK_STREAM]


class BinanceStream:
    def __init__(
        self,
        symbols: list[str],
        on_kline: Callable[[ClosedKline], Awaitable[None]],
        on_marks: Callable[[dict[str, float]], Awaitable[None]],
        on_reconnect: Callable[[], Awaitable[None]] | None = None,
        url: str = WS_URL,
        max_backoff: float = 60.0,
        silence_s: float = 30.0,
    ) -> None:
        self.silence_s = silence_s
        self.symbols = sorted(set(symbols))
        self.on_kline, self.on_marks, self.on_reconnect = on_kline, on_marks, on_reconnect
        self.url, self.max_backoff = url, max_backoff
        self.connected = False
        self.last_message_at = None
        self.disconnected_since = None
        self._restart = asyncio.Event()
        self._task: asyncio.Task | None = None

    def set_symbols(self, symbols: list[str]) -> None:
        new = sorted(set(symbols))
        if new != self.symbols:
            logger.info("WebSocket: đổi danh sách {} → {} cặp", len(self.symbols), len(new))
            self.symbols = new
            self._restart.set()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="binance-stream")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        backoff, first = 1.0, True
        while True:
            url = f"{self.url}?streams={'/'.join(stream_names(self.symbols))}"
            try:
                async with websockets.connect(url, ping_interval=20, max_size=2**23) as ws:
                    self.connected, self.disconnected_since = True, None
                    logger.info("WebSocket đã kết nối: {} cặp + mark price", len(self.symbols))
                    if not first and self.on_reconnect:
                        await self.on_reconnect()
                    first, backoff = False, 1.0
                    self._restart.clear()
                    await self._consume(ws)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — mọi lỗi mạng: kết nối lại
                logger.warning("WebSocket lỗi: {}: {}", type(e).__name__, e)
            self.connected = False
            self.disconnected_since = self.disconnected_since or utcnow()
            if not self._restart.is_set():
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, self.max_backoff)

    async def _consume(self, ws: Any) -> None:
        restart = asyncio.create_task(self._restart.wait())
        try:
            while not restart.done():
                recv = asyncio.create_task(ws.recv())
                done, _ = await asyncio.wait(
                    {recv, restart}, timeout=self.silence_s, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    recv.cancel()
                    raise TimeoutError(f"không nhận tin nào trong {self.silence_s:g}s")
                if recv not in done:
                    recv.cancel()
                    return  # đổi danh sách cặp → kết nối lại
                self.last_message_at = utcnow()
                item = parse_message(recv.result())
                try:
                    if isinstance(item, ClosedKline):
                        await self.on_kline(item)
                    elif item:
                        await self.on_marks(item)
                except Exception:  # noqa: BLE001 — lỗi xử lý không được làm rớt kết nối
                    logger.exception("Lỗi xử lý tin WebSocket")
        finally:
            restart.cancel()
