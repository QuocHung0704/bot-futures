"""Ghép khung lớn vào khung nhỏ KHÔNG nhìn trước tương lai.

Nến khung nhỏ mở lúc t (khung L) đóng lúc t + L. Tại thời điểm đó chỉ được dùng nến
khung lớn đã ĐÓNG, tức nến khung lớn có open_time + H ≤ t + L.

Ví dụ 1h ← 4h: nến 1h 10:00 (đóng 11:00) dùng nến 4h 04:00 (đóng 08:00), KHÔNG dùng
nến 4h 08:00 (còn chạy tới 12:00). Nến 1h 11:00 (đóng 12:00) mới dùng nến 4h 08:00.
"""

from collections.abc import Sequence

import pandas as pd

from app.data.timeframes import tf_delta
from app.storage.enums import Timeframe


def merge_higher_tf(
    lower: pd.DataFrame,
    higher: pd.DataFrame,
    lower_tf: Timeframe | str,
    higher_tf: Timeframe | str,
    columns: Sequence[str] | None = None,
    prefix: str | None = None,
) -> pd.DataFrame:
    """Thêm cột của khung lớn (đã đóng) vào từng nến khung nhỏ.

    `lower`, `higher` cần cột `open_time` (UTC, tăng dần). Cột thêm vào có tiền tố
    `prefix` (mặc định "<tf>_", vd "4h_close"). Nến khung nhỏ chưa có nến khung lớn
    nào đóng trước nó sẽ nhận NaN.
    """
    if tf_delta(higher_tf) < tf_delta(lower_tf):
        raise ValueError(f"{higher_tf} không phải khung lớn hơn {lower_tf}")
    prefix = prefix if prefix is not None else f"{Timeframe(higher_tf)}_"
    cols = [c for c in (columns or higher.columns) if c != "open_time"]

    right = higher[["open_time", *cols]].copy()
    right["_available_at"] = right["open_time"] + tf_delta(higher_tf)  # thời điểm đóng
    right = right.rename(columns={c: f"{prefix}{c}" for c in ["open_time", *cols]})

    left = lower.copy()
    left["_close_time"] = left["open_time"] + tf_delta(lower_tf)
    merged = pd.merge_asof(
        left.sort_values("_close_time"),
        right.sort_values("_available_at"),
        left_on="_close_time",
        right_on="_available_at",
        direction="backward",  # nến khung lớn gần nhất đã đóng ≤ lúc đóng nến khung nhỏ
    )
    merged.index = lower.index
    return merged.drop(columns=["_close_time", "_available_at"])
