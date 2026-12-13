"""Engine backtest: nạp dữ liệu, sinh tín hiệu bằng chính strategy live, mô phỏng lệnh.

- Universe point-in-time: tín hiệu tháng M chỉ được nhận nếu cặp có trong universe_snapshots
  tháng M.
- Không trùng lệnh cùng coin cùng hướng (đang chờ/đang mở) và cooldown giữa hai tín hiệu.
- Mỗi cặp xử lý độc lập trong một tiến trình con (CPU), nạp DB ở tiến trình chính.
"""

import asyncio
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import UTC, date, datetime

import pandas as pd
from loguru import logger

from app.config import Settings
from app.data.timeframes import add_months, to_utc
from app.scoring.filters import cooldown_ok
from app.storage import repositories as repo
from app.storage.db import session_scope
from app.storage.enums import Side, Timeframe
from app.strategies.trend_pullback import build_context, evaluate
from backtest.simulator import Bars, TradeResult, simulate_trade

TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1)
BTC = "BTCUSDT"
DB_CONCURRENCY = 4  # số cặp nạp nến từ DB cùng lúc (pool mặc định 5 + 10 overflow)


def _month(t: datetime) -> date:
    return date(t.year, t.month, 1)


def backtest_symbol(
    symbol: str,
    frames: dict[Timeframe, pd.DataFrame],
    btc_frames: dict[Timeframe, pd.DataFrame],
    settings: Settings,
    allowed_months: set[date] | None,
    start: datetime,
    end: datetime,
    slippage_pct: float,
) -> list[dict]:
    """Toàn bộ lệnh của một cặp (hàm thuần, chạy được trong tiến trình con)."""
    ctx = build_context(frames, settings, btc_frames)
    bars = Bars.from_context(ctx)
    results: list[TradeResult] = []
    last_signal: dict[Side, datetime] = {}
    busy_until: dict[Side, datetime] = {}
    for c in evaluate(ctx, symbol, settings):
        t = c.signal_time
        if not (start <= t < end):
            continue
        if allowed_months is not None and _month(t) not in allowed_months:
            continue
        if c.side in busy_until and t < busy_until[c.side]:
            continue  # lệnh cùng hướng còn đang chờ/đang mở
        if not cooldown_ok(last_signal.get(c.side), t, settings):
            continue
        r = simulate_trade(c, bars, settings, slippage_pct)
        results.append(r)
        last_signal[c.side] = t
        busy_until[c.side] = r.exit_time or c.expires_at
    return [{k: v for k, v in asdict(r).items() if k != "exits"} for r in results]


async def _load_frames(symbol: str, start: date) -> dict:
    """Nến 4 khung + funding lịch sử (khoá "funding") của một cặp."""
    async with session_scope() as s:
        frames: dict = {
            tf: await repo.load_candles(
                s,
                symbol,
                tf,
                start=to_utc(start if tf is not Timeframe.D1 else add_months(start, -5)),
            )
            for tf in TFS
        }
        frames["funding"] = await repo.load_funding(s, symbol, start=to_utc(start))
        return frames


async def run_backtest(
    settings: Settings,
    start: date,
    end: date | None = None,
    symbols: list[str] | None = None,
    slippage_pct: float | None = None,
    workers: int = 4,
    worker: Callable[..., list[dict]] | None = None,
) -> pd.DataFrame:
    """Chạy backtest trên universe point-in-time (hoặc danh sách `symbols`). Trả về bảng lệnh.

    `worker` (mặc định `backtest_symbol`) nhận (symbol, frames, btc_frames, settings,
    allowed_months, start, end, slippage) và trả về list dict — dùng lại cho phân tích khác.
    """
    worker = worker or backtest_symbol
    slippage = slippage_pct if slippage_pct is not None else settings.costs.slippage_pct[0]
    start_dt = to_utc(start)
    end_dt = to_utc(end) if end else datetime.now(UTC)
    load_start = add_months(date(start.year, start.month, 1), -settings.data.warmup_months_intraday)

    async with session_scope() as s:
        snap = await repo.load_universe_snapshots(s)
    allowed: dict[str, set[date]] = {}
    for m, sym in zip(snap["month"], snap["symbol"], strict=True):
        allowed.setdefault(sym, set()).add(m)
    if symbols is None:
        months = {_month(start_dt)} | {
            m for m in set(snap["month"]) if start_dt.date() <= m < end_dt.date()
        }
        symbols = sorted({sym for sym, ms in allowed.items() if ms & months})
        use_universe = True
    else:
        use_universe = False
    if not symbols:
        raise RuntimeError("Không có cặp nào: chạy `python -m app.data history` trước")

    btc_frames = await _load_frames(BTC, load_start)
    logger.info(
        "Backtest {} cặp | {} → {} | mode={} | trượt giá {}% | {} tiến trình",
        len(symbols), start_dt.date(), end_dt.date(), settings.mode.value, slippage, workers,
    )  # fmt: skip

    rows: list[dict] = []
    loop = asyncio.get_running_loop()
    sem = asyncio.Semaphore(workers * 2)  # giới hạn số cặp nạp sẵn trong RAM
    db_sem = asyncio.Semaphore(DB_CONCURRENCY)  # không vượt connection pool khi DB đang bận
    done = 0
    failed: list[str] = []

    with ProcessPoolExecutor(max_workers=workers) as pool:

        async def one(sym: str) -> None:
            nonlocal done
            async with sem:
                try:
                    if sym == BTC:
                        frames = btc_frames
                    else:
                        async with db_sem:
                            frames = await _load_frames(sym, load_start)
                    if frames[Timeframe.M15].empty or frames[Timeframe.H4].empty:
                        logger.warning("{}: thiếu nến intraday, bỏ qua", sym)
                        return
                    months = allowed.get(sym, set()) if use_universe else None
                    result = await loop.run_in_executor(
                        pool, worker, sym, frames, btc_frames, settings, months,
                        start_dt, end_dt, slippage,
                    )  # fmt: skip
                except Exception as e:  # noqa: BLE001 — một cặp lỗi không hỏng cả lượt
                    failed.append(sym)
                    logger.warning("{}: lỗi, bỏ qua ({}: {})", sym, type(e).__name__, e)
                    return
                rows.extend(result)
                done += 1
                if done % 25 == 0 or done == len(symbols):
                    logger.info("Đã xong {}/{} cặp, {} tín hiệu", done, len(symbols), len(rows))

        await asyncio.gather(*(one(sym) for sym in symbols))

    if failed:
        logger.warning("{} cặp lỗi bị bỏ qua: {}", len(failed), ", ".join(failed[:20]))

    trades = pd.DataFrame(rows)
    if not trades.empty:
        trades = trades.sort_values("signal_time").reset_index(drop=True)
    return trades
