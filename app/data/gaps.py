"""Phát hiện nến thiếu (hàm thuần)."""

from collections.abc import Sequence
from datetime import datetime

import pandas as pd

from app.data.timeframes import tf_delta
from app.storage.enums import Timeframe


def find_gaps(
    open_times: Sequence[datetime] | pd.Series, tf: Timeframe | str
) -> list[tuple[datetime, datetime]]:
    """Trả về các khoảng thiếu nến [start, end] (open_time của nến thiếu đầu tiên và cuối cùng).

    Chỉ xét bên trong khoảng dữ liệu đang có (từ nến đầu tới nến cuối), không coi
    phần trước khi niêm yết hay sau khi delist là thiếu.
    """
    times = pd.Series(pd.to_datetime(pd.Series(open_times), utc=True)).sort_values().unique()
    if len(times) < 2:
        return []
    step = pd.Timedelta(tf_delta(tf))
    s = pd.Series(times)
    diffs = s.diff()
    gaps: list[tuple[datetime, datetime]] = []
    for i in diffs.index[diffs > step]:
        start = s[i - 1] + step
        end = s[i] - step
        gaps.append((start.to_pydatetime(), end.to_pydatetime()))
    return gaps


def missing_count(gaps: list[tuple[datetime, datetime]], tf: Timeframe | str) -> int:
    step = tf_delta(tf)
    return sum(int((end - start) / step) + 1 for start, end in gaps)
