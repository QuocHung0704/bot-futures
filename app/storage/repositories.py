"""Truy cập dữ liệu: nến, symbol, universe, phái sinh.

Hàm nhận `AsyncSession` do nơi gọi quản lý transaction (xem `db.session_scope`).
"""

import io
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

import pandas as pd
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.storage.enums import SymbolStatus, Timeframe
from app.storage.models import (
    Candle,
    DerivativesSnapshot,
    FundingRate,
    Symbol,
    UniverseSnapshot,
)

_CANDLE_COLS = [
    "symbol",
    "timeframe",
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trade_count",
    "taker_buy_volume",
]
DATA_COLS = _CANDLE_COLS[2:]  # open_time … taker_buy_volume
FLOW_COLS = ("trade_count", "taker_buy_volume")


def _py_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """DataFrame → list dict với kiểu Python thuần (asyncpg không nhận numpy.int64/float64)."""
    return [
        {k: (v.item() if hasattr(v, "item") else v) for k, v in row.items()}
        for row in df.to_dict("records")
    ]


async def _asyncpg_conn(session: AsyncSession) -> Any:
    """Kết nối asyncpg gốc bên dưới session (dùng cho COPY), cùng transaction với session.

    Adapter asyncpg của SQLAlchemy chỉ gửi BEGIN khi có câu lệnh SQLAlchemy đầu tiên;
    lệnh gọi thẳng asyncpg trước đó sẽ chạy autocommit. Vì vậy chạy `SELECT 1` trước
    để chắc chắn mọi lệnh sau nằm trong transaction của session.
    """
    await session.execute(text("SELECT 1"))
    conn = await session.connection()
    raw = await conn.get_raw_connection()
    return raw.driver_connection


# --- candles -----------------------------------------------------------------
async def bulk_insert_candles(
    session: AsyncSession, df: pd.DataFrame, symbol: str, tf: Timeframe | str
) -> int:
    """Ghi nhiều nến nhanh: COPY vào bảng tạm → INSERT ... ON CONFLICT.

    Nến đã có (cùng symbol, timeframe, open_time) giữ nguyên giá → chạy lại không nhân đôi;
    riêng cột dòng tiền (trade_count, taker_buy_volume) được ĐIỀN nếu đang trống (tải bổ sung).
    Trả về số dòng thêm mới + được điền dòng tiền.
    """
    if df.empty:
        return 0
    out = df.reindex(columns=DATA_COLS).copy()  # thiếu cột dòng tiền → NULL
    out["trade_count"] = out["trade_count"].round().astype("Int64")
    out.insert(0, "timeframe", str(Timeframe(tf)))
    out.insert(0, "symbol", symbol)
    out["open_time"] = out["open_time"].dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    buf = io.BytesIO(out.to_csv(index=False, header=False).encode())

    conn = await _asyncpg_conn(session)
    await conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS tmp_candles "
        "(LIKE candles INCLUDING DEFAULTS) ON COMMIT DELETE ROWS"
    )
    await conn.copy_to_table("tmp_candles", source=buf, columns=_CANDLE_COLS, format="csv")
    status = await conn.execute(
        f"INSERT INTO candles ({', '.join(_CANDLE_COLS)}) "
        f"SELECT {', '.join(_CANDLE_COLS)} FROM tmp_candles "
        "ON CONFLICT (symbol, timeframe, open_time) DO UPDATE SET "
        "taker_buy_volume = EXCLUDED.taker_buy_volume, trade_count = EXCLUDED.trade_count "
        "WHERE candles.taker_buy_volume IS NULL AND EXCLUDED.taker_buy_volume IS NOT NULL"
    )
    await conn.execute("TRUNCATE tmp_candles")
    return int(status.split()[-1])  # "INSERT 0 <n>"


async def load_candles(
    session: AsyncSession,
    symbol: str,
    tf: Timeframe | str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Đọc nến ra DataFrame (giá dạng float), sắp theo open_time tăng dần. `end` không bao gồm."""
    q = select(
        Candle.open_time,
        Candle.open,
        Candle.high,
        Candle.low,
        Candle.close,
        Candle.volume,
        Candle.quote_volume,
        Candle.trade_count,
        Candle.taker_buy_volume,
    ).where(Candle.symbol == symbol, Candle.timeframe == str(Timeframe(tf)))
    if start is not None:
        q = q.where(Candle.open_time >= start)
    if end is not None:
        q = q.where(Candle.open_time < end)
    rows = (await session.execute(q.order_by(Candle.open_time))).all()
    df = pd.DataFrame(rows, columns=DATA_COLS)
    cols = [c for c in DATA_COLS if c != "open_time"]
    df[cols] = df[cols].astype("float64")
    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
    return df


async def candle_month_counts(
    session: AsyncSession, symbol: str, tf: Timeframe | str, require_flow: bool = False
) -> dict[date, int]:
    """Số nến theo từng tháng (UTC) — dùng để bỏ qua tháng đã tải đủ.

    `require_flow=True`: chỉ đếm nến đã có dữ liệu dòng tiền (để tải bổ sung).
    """
    month = func.date_trunc("month", func.timezone("UTC", Candle.open_time))
    q = (
        select(month, func.count())
        .where(Candle.symbol == symbol, Candle.timeframe == str(Timeframe(tf)))
        .group_by(month)
    )
    if require_flow:
        q = q.where(Candle.taker_buy_volume.is_not(None))
    return {m.date(): n for m, n in (await session.execute(q)).all()}


async def last_open_time(
    session: AsyncSession, symbol: str, tf: Timeframe | str
) -> datetime | None:
    q = select(func.max(Candle.open_time)).where(
        Candle.symbol == symbol, Candle.timeframe == str(Timeframe(tf))
    )
    return (await session.execute(q)).scalar()


async def candle_symbols(session: AsyncSession, tf: Timeframe | str) -> list[str]:
    q = text("SELECT DISTINCT symbol FROM candles WHERE timeframe = :tf ORDER BY symbol")
    return list((await session.execute(q, {"tf": str(Timeframe(tf))})).scalars())


async def load_daily_quote_volume(
    session: AsyncSession, start: datetime, end: datetime
) -> pd.DataFrame:
    """Volume USDT theo ngày của MỌI symbol trong [start, end) — đầu vào xếp hạng universe."""
    q = select(Candle.symbol, Candle.open_time, Candle.quote_volume).where(
        Candle.timeframe == Timeframe.D1.value,
        Candle.open_time >= start,
        Candle.open_time < end,
    )
    rows = (await session.execute(q)).all()
    df = pd.DataFrame(rows, columns=["symbol", "open_time", "quote_volume"])
    df["quote_volume"] = df["quote_volume"].astype("float64")
    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
    return df


# --- symbols -----------------------------------------------------------------
async def upsert_symbols(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Thêm/cập nhật symbol (khoá: symbol). `excluded` do người dùng đặt nên không ghi đè."""
    if not rows:
        return
    stmt = insert(Symbol).values(rows)
    cols = {c: stmt.excluded[c] for c in rows[0] if c not in ("symbol", "excluded")}
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[Symbol.symbol], set_={**cols, "updated_at": func.now()}
        )
    )


async def mark_delisted(session: AsyncSession, active_symbols: Iterable[str]) -> int:
    """Symbol không còn trong danh sách active của sàn → delisted, rời universe."""
    result = await session.execute(
        update(Symbol)
        .where(Symbol.symbol.not_in(list(active_symbols)))
        .where(Symbol.status != SymbolStatus.DELISTED.value)
        .values(status=SymbolStatus.DELISTED.value, in_universe=False, updated_at=func.now())
    )
    return result.rowcount or 0


async def universe_symbols(session: AsyncSession) -> list[str]:
    """Symbol đang trong universe live (không bị loại trừ), theo hạng volume."""
    q = (
        select(Symbol.symbol)
        .where(Symbol.in_universe.is_(True), Symbol.excluded.is_(False))
        .order_by(Symbol.volume_rank)
    )
    return list((await session.execute(q)).scalars())


# --- universe_snapshots ------------------------------------------------------
async def replace_universe_snapshots(session: AsyncSession, df: pd.DataFrame) -> None:
    """Ghi đè snapshot các tháng có trong df.

    Cột: month, symbol, rank, avg_quote_volume_usd.
    """
    if df.empty:
        return
    months = sorted(set(df["month"]))
    await session.execute(delete(UniverseSnapshot).where(UniverseSnapshot.month.in_(months)))
    await session.execute(insert(UniverseSnapshot).values(_py_records(df)))


async def load_universe_snapshots(session: AsyncSession) -> pd.DataFrame:
    q = select(
        UniverseSnapshot.month,
        UniverseSnapshot.symbol,
        UniverseSnapshot.rank,
        UniverseSnapshot.avg_quote_volume_usd,
    ).order_by(UniverseSnapshot.month, UniverseSnapshot.rank)
    rows = (await session.execute(q)).all()
    return pd.DataFrame(rows, columns=["month", "symbol", "rank", "avg_quote_volume_usd"])


# --- derivatives_snapshots ---------------------------------------------------
async def insert_derivatives(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    if rows:
        await session.execute(insert(DerivativesSnapshot).values(rows).on_conflict_do_nothing())


# --- funding_rates -----------------------------------------------------------
async def upsert_funding(session: AsyncSession, symbol: str, rows: list[dict[str, Any]]) -> int:
    """Ghi lịch sử funding (bỏ qua kỳ đã có). rows: funding_time, funding_rate, mark_price."""
    if not rows:
        return 0
    values = [{"symbol": symbol, **r} for r in rows]
    total = 0
    for i in range(0, len(values), 5000):  # giới hạn số tham số mỗi câu lệnh
        res = await session.execute(
            insert(FundingRate).values(values[i : i + 5000]).on_conflict_do_nothing()
        )
        total += res.rowcount or 0
    return total


async def last_funding_time(session: AsyncSession, symbol: str) -> datetime | None:
    q = select(func.max(FundingRate.funding_time)).where(FundingRate.symbol == symbol)
    return (await session.execute(q)).scalar()


async def load_funding(
    session: AsyncSession, symbol: str, start: datetime | None = None
) -> pd.DataFrame:
    """Funding theo thời gian: cột funding_time (UTC), funding_rate (float)."""
    q = select(FundingRate.funding_time, FundingRate.funding_rate).where(
        FundingRate.symbol == symbol
    )
    if start is not None:
        q = q.where(FundingRate.funding_time >= start)
    rows = (await session.execute(q.order_by(FundingRate.funding_time))).all()
    df = pd.DataFrame(rows, columns=["funding_time", "funding_rate"])
    df["funding_rate"] = df["funding_rate"].astype("float64")
    df["funding_time"] = pd.to_datetime(df["funding_time"], utc=True)
    return df
