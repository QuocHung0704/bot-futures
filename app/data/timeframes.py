"""Tiện ích khung thời gian. Mọi thời gian là UTC."""

from datetime import UTC, date, datetime, timedelta

import pandas as pd

from app.storage.enums import Timeframe

TF_DELTA: dict[Timeframe, timedelta] = {
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}


def tf_delta(tf: Timeframe | str) -> timedelta:
    return TF_DELTA[Timeframe(tf)]


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_closed(open_time: datetime, tf: Timeframe | str, now: datetime | None = None) -> bool:
    """Nến đã đóng khi thời điểm hiện tại ≥ open_time + độ dài khung."""
    return open_time + tf_delta(tf) <= (now or utcnow())


def drop_unclosed(
    df: pd.DataFrame, tf: Timeframe | str, now: datetime | None = None
) -> pd.DataFrame:
    """Bỏ các nến chưa đóng (invariant: chỉ tính trên nến đã đóng)."""
    if df.empty:
        return df
    cutoff = pd.Timestamp(now or utcnow()) - tf_delta(tf)
    return df[df["open_time"] <= cutoff]


def month_starts(start: date, end: date) -> list[date]:
    """Danh sách ngày đầu tháng từ tháng chứa `start` tới tháng chứa `end` (bao gồm)."""
    cur = date(start.year, start.month, 1)
    out: list[date] = []
    while cur <= end:
        out.append(cur)
        cur = add_months(cur, 1)
    return out


def add_months(d: date, months: int) -> date:
    """Cộng/trừ tháng cho ngày đầu tháng."""
    idx = d.year * 12 + (d.month - 1) + months
    return date(idx // 12, idx % 12 + 1, 1)


def to_utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=UTC)
