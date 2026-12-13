"""Client ccxt bất đồng bộ cho Binance USD-M (dữ liệu public, không cần API key)."""

from datetime import datetime

import ccxt.async_support as ccxt
import pandas as pd

from app.config import get_settings
from app.data.binance_vision import normalize_open_time
from app.data.timeframes import drop_unclosed, tf_delta, utcnow
from app.storage.enums import Timeframe

KLINES_LIMIT = 1500  # tối đa mỗi request của /fapi/v1/klines


def create_exchange() -> ccxt.Exchange:
    """Tạo client sàn theo EXCHANGE trong config. Nhớ `await ex.close()` khi xong."""
    exchange_cls = getattr(ccxt, get_settings().exchange)
    return exchange_cls({"enableRateLimit": True, "options": {"defaultType": "future"}})


def klines_to_df(rows: list[list]) -> pd.DataFrame:
    """Kline thô của Binance → DataFrame cùng định dạng với binance_vision.parse_kline_zip."""
    df = pd.DataFrame(
        [[r[0], r[1], r[2], r[3], r[4], r[5], r[7]] for r in rows],
        columns=["open_time", "open", "high", "low", "close", "volume", "quote_volume"],
    )
    if df.empty:
        return normalize_open_time(df.astype({"open_time": "int64"}))
    df = df.astype({"open_time": "int64"} | {c: "float64" for c in df.columns[1:]})
    return normalize_open_time(df)


async def fetch_closed_klines(
    ex: ccxt.Exchange,
    symbol_id: str,
    tf: Timeframe | str,
    start: datetime,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Lấy nến ĐÃ ĐÓNG từ `start` tới `end` (mặc định: bây giờ), tự phân trang.

    Dùng endpoint thô /fapi/v1/klines để có cả quote_volume (fetch_ohlcv của ccxt bỏ cột này).
    `symbol_id` là id sàn, vd "BTCUSDT".
    """
    now = utcnow()
    end = min(end or now, now)
    step_ms = int(tf_delta(tf).total_seconds() * 1000)
    cursor = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    frames: list[pd.DataFrame] = []
    while cursor <= end_ms:
        rows = await ex.fapiPublicGetKlines(
            {
                "symbol": symbol_id,
                "interval": str(Timeframe(tf)),
                "startTime": cursor,
                "endTime": end_ms,
                "limit": KLINES_LIMIT,
            }
        )
        if not rows:
            break
        frames.append(klines_to_df(rows))
        last_open = int(rows[-1][0])
        if len(rows) < KLINES_LIMIT:
            break
        cursor = last_open + step_ms
    if not frames:
        return klines_to_df([])
    df = pd.concat(frames, ignore_index=True).drop_duplicates("open_time")
    return drop_unclosed(df, tf, now).reset_index(drop=True)
