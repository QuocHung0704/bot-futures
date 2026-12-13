"""Test tích hợp với Postgres thật (cần `docker compose up -d postgres`)."""

from datetime import date

import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.storage import repositories as repo

pytestmark = pytest.mark.db


def _candles(n: int, start: str = "2025-01-01") -> pd.DataFrame:
    t = pd.date_range(start, periods=n, freq="1h", tz="UTC")
    return pd.DataFrame(
        {
            "open_time": t,
            "open": 100.1,
            "high": 101.25,
            "low": 99.5,
            "close": 100.75,
            "volume": 12.345,
            "quote_volume": 1243.5,
        }
    )


async def test_bulk_insert_is_idempotent(db_session: AsyncSession) -> None:
    df = _candles(48)
    async with db_session.begin():
        assert await repo.bulk_insert_candles(db_session, df, "BTCUSDT", "1h") == 48
    async with db_session.begin():
        # Ghi lại cùng dữ liệu + 2 nến mới → chỉ thêm 2.
        assert await repo.bulk_insert_candles(db_session, _candles(50), "BTCUSDT", "1h") == 2


async def test_load_roundtrip_exact_values(db_session: AsyncSession) -> None:
    async with db_session.begin():
        await repo.bulk_insert_candles(db_session, _candles(3), "ETHUSDT", "1h")
    async with db_session.begin():
        out = await repo.load_candles(db_session, "ETHUSDT", "1h")
        counts = await repo.candle_month_counts(db_session, "ETHUSDT", "1h")
        last = await repo.last_open_time(db_session, "ETHUSDT", "1h")
    assert len(out) == 3
    assert out["open_time"].is_monotonic_increasing
    assert out["high"].iloc[0] == 101.25 and out["quote_volume"].iloc[0] == 1243.5
    assert counts == {date(2025, 1, 1): 3}
    assert last == out["open_time"].iloc[-1].to_pydatetime()


async def test_load_respects_range(db_session: AsyncSession) -> None:
    async with db_session.begin():
        await repo.bulk_insert_candles(db_session, _candles(10), "BTCUSDT", "1h")
    async with db_session.begin():
        out = await repo.load_candles(
            db_session,
            "BTCUSDT",
            "1h",
            start=pd.Timestamp("2025-01-01T02:00Z").to_pydatetime(),
            end=pd.Timestamp("2025-01-01T05:00Z").to_pydatetime(),
        )
    assert list(out["open_time"].dt.hour) == [2, 3, 4]  # end không bao gồm


async def test_universe_snapshots_replace(db_session: AsyncSession) -> None:
    snap = pd.DataFrame(
        {
            "month": [date(2025, 2, 1)] * 2,
            "symbol": ["BTCUSDT", "ETHUSDT"],
            "rank": [1, 2],
            "avg_quote_volume_usd": [9e9, 5e9],
        }
    )
    async with db_session.begin():
        await repo.replace_universe_snapshots(db_session, snap)
    async with db_session.begin():
        await repo.replace_universe_snapshots(db_session, snap.head(1))  # ghi đè tháng 2
    async with db_session.begin():
        out = await repo.load_universe_snapshots(db_session)
    assert list(out["symbol"]) == ["BTCUSDT"]


async def test_flow_columns_are_filled_without_touching_prices(db_session: AsyncSession) -> None:
    old = _candles(3)  # nến cũ chưa có dòng tiền
    async with db_session.begin():
        assert await repo.bulk_insert_candles(db_session, old, "BTCUSDT", "1h") == 3
    new = _candles(3).assign(close=999.0, trade_count=[10.0, 11.0, 12.0],
                             taker_buy_volume=[5.5, 6.0, 6.5])  # fmt: skip
    async with db_session.begin():
        assert await repo.bulk_insert_candles(db_session, new, "BTCUSDT", "1h") == 3
        # chạy lại lần nữa: đã có dòng tiền → không cập nhật gì
        assert await repo.bulk_insert_candles(db_session, new, "BTCUSDT", "1h") == 0
    async with db_session.begin():
        out = await repo.load_candles(db_session, "BTCUSDT", "1h")
        flow = await repo.candle_month_counts(db_session, "BTCUSDT", "1h", require_flow=True)
    assert list(out["close"]) == [100.75] * 3  # giá giữ nguyên
    assert list(out["taker_buy_volume"]) == [5.5, 6.0, 6.5]
    assert list(out["trade_count"]) == [10, 11, 12]
    assert flow == {date(2025, 1, 1): 3}
