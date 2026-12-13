"""Thống kê kết quả tín hiệu (dùng cho /stats và báo cáo hằng ngày)."""

from datetime import datetime

import pandas as pd
from sqlalchemy import select

from app.storage.db import session_scope
from app.storage.models import Signal
from backtest.metrics import summarize

COLUMNS = ["signal_time", "fill_time", "exit_time", "state", "result_r", "tp1_hit", "setup",
           "mode"]  # fmt: skip


async def signals_frame(since: datetime, until: datetime | None = None) -> pd.DataFrame:
    """Tín hiệu tạo trong [since, until) dạng bảng giống kết quả backtest."""
    q = select(Signal).where(Signal.created_at >= since)
    if until is not None:
        q = q.where(Signal.created_at < until)
    async with session_scope() as s:
        rows = (await s.execute(q)).scalars().all()
    return pd.DataFrame(
        [
            {
                "signal_time": r.created_at,
                "fill_time": r.filled_at,
                "exit_time": r.closed_at,
                "state": r.state,
                "result_r": float(r.result_r) if r.result_r is not None else None,
                "tp1_hit": r.tp1_hit_at is not None,
                "setup": r.setup,
                "mode": r.mode,
            }
            for r in rows
        ],
        columns=COLUMNS,
    )


def stats_lines(df: pd.DataFrame, risk_pct: float) -> list[str]:
    """Các dòng thống kê: số tín hiệu, winrate, TP1, R TB, expectancy, PF, theo setup/chế độ."""
    closed = df[df["exit_time"].notna() & df["result_r"].notna()]
    lines = [f"Tín hiệu: {len(df)} · đã đóng: {len(closed)}"]
    s = summarize(closed, risk_pct) if len(closed) else {}
    if not s.get("trades"):
        return lines
    lines += [
        f"Winrate: {s['winrate']:.1%} · chạm TP1: {s['tp1_rate']:.1%}",
        f"Thắng TB {s['avg_win_r']:+.2f}R · thua TB {s['avg_loss_r']:+.2f}R",
        f"Expectancy: {s['expectancy_r']:+.3f}R · PF {s['profit_factor']:.2f}",
        f"Tổng: {s['total_r']:+.2f}R · DD {s['max_dd_r']:.2f}R",
    ]
    for (setup, mode), g in closed[closed["fill_time"].notna()].groupby(["setup", "mode"]):
        gs = summarize(g, risk_pct)
        if gs.get("trades"):
            lines.append(
                f"· {setup}/{mode}: {gs['trades']} lệnh, WR {gs['winrate']:.0%}, "
                f"E {gs['expectancy_r']:+.2f}R"
            )
    return lines
