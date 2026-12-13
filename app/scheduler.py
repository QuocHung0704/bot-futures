"""Job định kỳ (APScheduler, giờ UTC).

- Mỗi `data.derivatives_interval_min` phút: chụp OI/funding/mark price cho universe.
- Hằng ngày lúc `data.universe_refresh_utc`: cập nhật universe, bù nến mới cho universe + BTC.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from app.config import get_settings
from app.data import history
from app.data.derivatives import snapshot_derivatives
from app.data.timeframes import utcnow
from app.data.universe import refresh_live_universe
from app.storage import repositories as repo
from app.storage.db import session_scope


async def job_derivatives(ex: Any) -> None:
    try:
        async with session_scope() as s:
            symbols = await repo.universe_symbols(s)
        if not symbols:
            symbols = await refresh_live_universe(ex)
        await snapshot_derivatives(ex, symbols)
    except Exception:  # noqa: BLE001 — job lỗi không được làm chết scheduler
        logger.exception("Job phái sinh lỗi")


async def job_daily(ex: Any, after: Callable[[], Awaitable[None]] | None = None) -> None:
    try:
        symbols = await refresh_live_universe(ex)
        await history.sync_tail(sorted(set(symbols) | {history.BTC}), history.ALL_TFS)
        if after is not None:
            await after()
    except Exception:  # noqa: BLE001
        logger.exception("Job hằng ngày lỗi")


def create_scheduler(
    ex: Any, after_daily: Callable[[], Awaitable[None]] | None = None
) -> AsyncIOScheduler:
    """`after_daily`: gọi sau khi cập nhật universe hằng ngày (vd đổi danh sách WebSocket)."""
    cfg = get_settings().data
    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        job_derivatives,
        "interval",
        minutes=cfg.derivatives_interval_min,
        args=[ex],
        next_run_time=utcnow(),  # chạy ngay khi khởi động
        id="derivatives",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        job_daily,
        "cron",
        hour=cfg.universe_refresh_utc.hour,
        minute=cfg.universe_refresh_utc.minute,
        args=[ex, after_daily],
        id="daily",
        max_instances=1,
        coalesce=True,
    )
    return scheduler
