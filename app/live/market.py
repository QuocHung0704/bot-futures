"""Trạng thái thị trường realtime: nến các khung trong RAM, đồng bộ với DB.

- Khởi tạo: bù nến mới nhất bằng REST rồi nạp N nến gần nhất mỗi khung từ DB.
- Nến 15m đóng (từ WebSocket): GHI DB TRƯỚC, rồi thêm vào RAM; khi tới mốc đóng của 1h/4h/1d
  thì gộp từ 15m (OHLCV + quote_volume như sàn) → ghi DB → thêm vào RAM.
- Thiếu nến (mất kết nối) → bù bằng REST trước khi nhận nến mới.
"""

import asyncio
from datetime import datetime

import pandas as pd
from loguru import logger

from app.config import Settings
from app.data.exchange import fetch_closed_klines
from app.data.timeframes import tf_delta, utcnow
from app.storage import repositories as repo
from app.storage.db import session_scope
from app.storage.enums import Timeframe

TF = Timeframe
HIGHER = (TF.H1, TF.H4, TF.D1)
COLS = ["open_time", "open", "high", "low", "close", "volume", "quote_volume", "trade_count",
        "taker_buy_volume"]  # fmt: skip


def aggregate(m15: pd.DataFrame, tf: Timeframe, period_start: pd.Timestamp) -> dict | None:
    """Gộp các nến 15m trong [period_start, period_start + tf) thành một nến tf.

    Trả None nếu chưa đủ số nến 15m (vd thiếu dữ liệu) — không tạo nến khung lớn sai.
    """
    end = period_start + tf_delta(tf)
    part = m15[(m15["open_time"] >= period_start) & (m15["open_time"] < end)]
    need = int(tf_delta(tf) / tf_delta(TF.M15))
    if len(part) != need:
        return None
    return {
        "open_time": period_start,
        "open": float(part["open"].iloc[0]),
        "high": float(part["high"].max()),
        "low": float(part["low"].min()),
        "close": float(part["close"].iloc[-1]),
        "volume": float(part["volume"].sum()),
        "quote_volume": float(part["quote_volume"].sum()),
        # min_count=len: thiếu dòng tiền ở bất kỳ nến 15m nào → NaN (không cộng thiếu)
        "trade_count": float(part["trade_count"].sum(min_count=len(part))),
        "taker_buy_volume": float(part["taker_buy_volume"].sum(min_count=len(part))),
    }


class MarketState:
    def __init__(self, settings: Settings, exchange: object) -> None:
        self.settings = settings
        self.ex = exchange
        live = settings.live
        self.max_bars = {TF.M15: live.bars_15m, TF.H1: live.bars_1h, TF.H4: live.bars_4h,
                         TF.D1: live.bars_1d}  # fmt: skip
        self._frames: dict[str, dict[Timeframe, pd.DataFrame]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # --- truy cập ------------------------------------------------------------
    def symbols(self) -> list[str]:
        return sorted(self._frames)

    def frames(self, symbol: str) -> dict[Timeframe, pd.DataFrame]:
        return self._frames[symbol]

    def last_open_time(self, symbol: str, tf: Timeframe = TF.M15) -> pd.Timestamp | None:
        df = self._frames.get(symbol, {}).get(tf)
        return None if df is None or df.empty else df["open_time"].iloc[-1]

    def last_close(self, symbol: str) -> float | None:
        df = self._frames.get(symbol, {}).get(TF.M15)
        return None if df is None or df.empty else float(df["close"].iloc[-1])

    # --- nạp ban đầu ----------------------------------------------------------
    async def load(self, symbols: list[str]) -> None:
        """Nạp các cặp chưa có trong RAM (bù đuôi REST trước để DB mới nhất)."""
        new = [s for s in symbols if s not in self._frames]
        if not new:
            return
        from app.data import history  # tránh import vòng khi khởi động

        await history.sync_tail(new, list(TF))
        now = utcnow()
        for sym in new:
            frames = {}
            async with session_scope() as s:
                for tf, n in self.max_bars.items():
                    start = now - tf_delta(tf) * (n + 2)
                    frames[tf] = (await repo.load_candles(s, sym, tf, start=start))[COLS]
            for tf, n in self.max_bars.items():
                if len(frames[tf]) < n // 2:  # coin mới vào universe: tải khởi đầu bằng REST
                    df = await fetch_closed_klines(self.ex, sym, tf, now - tf_delta(tf) * (n + 2))
                    async with session_scope() as s:
                        await repo.bulk_insert_candles(s, df, sym, tf)
                    frames[tf] = df[COLS].reset_index(drop=True)
            if frames[TF.M15].empty:
                logger.warning("{}: không lấy được nến 15m, bỏ qua", sym)
                continue
            self._frames[sym] = frames
            self._locks[sym] = asyncio.Lock()
        logger.info("MarketState: nạp {} cặp", len(new))

    def drop(self, symbols: list[str]) -> None:
        for s in symbols:
            self._frames.pop(s, None)
            self._locks.pop(s, None)

    # --- nến mới -------------------------------------------------------------
    async def add_closed_15m(self, symbol: str, candle: dict) -> list[Timeframe]:
        """Thêm một nến 15m đã đóng. Trả về các khung lớn vừa đóng theo nến này."""
        if symbol not in self._frames:
            return []
        async with self._locks[symbol]:
            last = self.last_open_time(symbol)
            t = pd.Timestamp(candle["open_time"])
            if last is not None and t <= last:
                return []  # trùng
            rows = [candle]
            if last is not None and t > last + tf_delta(TF.M15):
                gap = await fetch_closed_klines(
                    self.ex,
                    symbol,
                    TF.M15,
                    (last + tf_delta(TF.M15)).to_pydatetime(),
                    t.to_pydatetime(),
                )
                rows = [
                    r for r in gap[COLS].to_dict("records") if pd.Timestamp(r["open_time"]) < t
                ] + rows
                logger.info("{}: bù {} nến 15m thiếu", symbol, len(rows) - 1)
            closed: list[Timeframe] = []
            for row in rows:
                closed += await self._append(symbol, TF.M15, row)
            return closed

    async def _append(self, symbol: str, tf: Timeframe, row: dict) -> list[Timeframe]:
        df_row = pd.DataFrame([row])[COLS]
        df_row["open_time"] = pd.to_datetime(df_row["open_time"], utc=True)
        async with session_scope() as s:  # lưu trước
            await repo.bulk_insert_candles(s, df_row, symbol, tf)
        frame = pd.concat([self._frames[symbol][tf], df_row], ignore_index=True)
        self._frames[symbol][tf] = frame.iloc[-self.max_bars[tf] :].reset_index(drop=True)
        if tf is not TF.M15:
            return []
        closed: list[Timeframe] = []
        close_time = df_row["open_time"].iloc[0] + tf_delta(TF.M15)
        for higher in HIGHER:
            step = tf_delta(higher)
            if (close_time - pd.Timestamp(0, tz="UTC")) % step == pd.Timedelta(0):
                agg = aggregate(self._frames[symbol][TF.M15], higher, close_time - step)
                last_h = self.last_open_time(symbol, higher)
                if agg and (last_h is None or agg["open_time"] > last_h):
                    await self._append(symbol, higher, agg)
                    closed.append(higher)
        return closed

    async def backfill_all(self) -> None:
        """Sau khi WebSocket kết nối lại: bù nến 15m thiếu cho mọi cặp."""
        now = utcnow()
        for sym in self.symbols():
            last = self.last_open_time(sym)
            if last is None or now - (last + tf_delta(TF.M15)) < tf_delta(TF.M15):
                continue
            df = await fetch_closed_klines(
                self.ex, sym, TF.M15, (last + tf_delta(TF.M15)).to_pydatetime()
            )
            for row in df[COLS].to_dict("records"):
                await self.add_closed_15m(sym, row)

    def staleness(self, now: datetime | None = None) -> pd.Timedelta | None:
        """Thời gian kể từ nến 15m mới nhất đóng (theo BTC) — dùng cho cảnh báo hệ thống."""
        last = self.last_open_time("BTCUSDT")
        if last is None:
            return None
        return pd.Timestamp(now or utcnow()) - (last + tf_delta(TF.M15))
