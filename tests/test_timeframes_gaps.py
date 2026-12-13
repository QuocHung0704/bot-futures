from datetime import UTC, date, datetime, timedelta

import pandas as pd

from app.data.gaps import find_gaps, missing_count
from app.data.timeframes import add_months, drop_unclosed, is_closed, month_starts


def _t(h: int, m: int = 0) -> datetime:
    return datetime(2025, 1, 1, h, m, tzinfo=UTC)


def test_is_closed() -> None:
    now = _t(10, 0)
    assert is_closed(_t(9), "1h", now)  # 9:00–10:00 vừa đóng
    assert not is_closed(_t(9, 30), "1h", now)
    assert not is_closed(_t(9, 50), "15m", now)
    assert is_closed(_t(9, 45), "15m", now)


def test_drop_unclosed_removes_running_candle() -> None:
    df = pd.DataFrame({"open_time": pd.to_datetime([_t(8), _t(9), _t(10)], utc=True)})
    out = drop_unclosed(df, "1h", now=_t(10, 30))
    assert list(out["open_time"].dt.hour) == [8, 9]


def test_month_helpers() -> None:
    assert month_starts(date(2024, 11, 15), date(2025, 2, 3)) == [
        date(2024, 11, 1),
        date(2024, 12, 1),
        date(2025, 1, 1),
        date(2025, 2, 1),
    ]
    assert add_months(date(2025, 1, 1), -7) == date(2024, 6, 1)
    assert add_months(date(2024, 12, 1), 1) == date(2025, 1, 1)


def test_find_gaps_none_when_continuous() -> None:
    times = [_t(0) + timedelta(hours=i) for i in range(24)]
    assert find_gaps(times, "1h") == []


def test_find_gaps_detects_missing_block() -> None:
    times = [_t(h) for h in (0, 1, 2, 5, 6)]  # thiếu 3:00 và 4:00
    gaps = find_gaps(times, "1h")
    assert gaps == [(_t(3), _t(4))]
    assert missing_count(gaps, "1h") == 2


def test_find_gaps_unsorted_and_duplicates() -> None:
    times = [_t(2), _t(0), _t(0), _t(3)]  # thiếu 1:00
    assert find_gaps(times, "1h") == [(_t(1), _t(1))]
