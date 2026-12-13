"""Chỉ số đánh giá backtest (SPEC §14). Hàm thuần trên DataFrame các lệnh."""

from typing import Any

import numpy as np
import pandas as pd


def summarize(trades: pd.DataFrame, risk_pct: float = 1.0) -> dict[str, Any]:
    """Tóm tắt kết quả. `trades`: cột state, result_r, tp1_hit, fill_time, exit_time.

    Thắng = tổng R sau phí > 0 (lệnh chạm TP1 rồi về hoà vốn có lãi phần đã chốt vẫn là thắng).
    Drawdown tính trên đường R cộng dồn theo thời điểm đóng lệnh; % ≈ R × risk_pct.
    """
    n_signals = len(trades)
    filled = trades[trades["fill_time"].notna()].sort_values("exit_time")
    n = len(filled)
    out: dict[str, Any] = {
        "signals": n_signals,
        "trades": n,
        "expired": int((trades["state"] == "EXPIRED").sum()),
        "cancelled": int((trades["state"] == "CANCELLED").sum()),
    }
    if n == 0:
        return out | {"expectancy_r": float("nan")}

    r = filled["result_r"].to_numpy()
    wins, losses = r[r > 0], r[r <= 0]
    equity = np.cumsum(r)
    peak = np.maximum.accumulate(np.r_[0.0, equity])[1:]
    max_dd_r = float((peak - equity).max())
    streak = longest = 0
    for x in r:
        streak = streak + 1 if x <= 0 else 0
        longest = max(longest, streak)
    gross_win, gross_loss = wins.sum(), -losses.sum()
    return out | {
        "winrate": len(wins) / n,
        "tp1_rate": float(filled["tp1_hit"].mean()),
        "avg_win_r": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss_r": float(losses.mean()) if len(losses) else 0.0,
        "expectancy_r": float(r.mean()),
        "total_r": float(r.sum()),
        "profit_factor": float(gross_win / gross_loss) if gross_loss > 0 else float("inf"),
        "max_dd_r": max_dd_r,
        "max_dd_pct": max_dd_r * risk_pct,
        "longest_losing_streak": longest,
        "by_state": filled["state"].value_counts().to_dict(),
    }


def breakdown(trades: pd.DataFrame, by: str, risk_pct: float = 1.0) -> pd.DataFrame:
    """Tóm tắt theo nhóm (vd side, grade, symbol, quý)."""
    rows = []
    for key, grp in trades.groupby(by, sort=True):
        s = summarize(grp, risk_pct)
        rows.append({by: key} | {k: v for k, v in s.items() if k != "by_state"})
    return pd.DataFrame(rows)


def walk_forward_split(trades: pd.DataFrame, split_time: pd.Timestamp) -> dict[str, pd.DataFrame]:
    """Chia theo thời điểm tín hiệu: in-sample (trước) / out-of-sample (sau)."""
    t = pd.to_datetime(trades["signal_time"], utc=True)
    return {"in_sample": trades[t < split_time], "out_of_sample": trades[t >= split_time]}
