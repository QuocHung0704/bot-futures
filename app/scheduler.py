"""Job định kỳ (APScheduler, giờ UTC).

- Mỗi `data.derivatives_interval_min` phút: chụp OI/funding/mark price cho universe.
- Hằng ngày lúc `data.universe_refresh_utc`: cập nhật universe, bù nến mới cho universe + BTC.
- Mỗi phút: watchdog (WebSocket, nến 15m, heartbeat cho healthcheck Docker).
- Hằng ngày lúc `bot.daily_report_local` (giờ VN): báo cáo tín hiệu và kết quả paper.
Job lỗi → ghi log + cảnh báo hệ thống (`on_error`), scheduler vẫn chạy tiếp.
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

Job = Callable[[], Awaitable[None]]
OnError = Callable[[str], Awaitable[None]]


def _guard(name: str, fn: Job, on_error: OnError | None) -> Job:
    """Bọc job: lỗi không làm chết scheduler, có cảnh báo."""

    async def run() -> None:
        try:
            await fn()
        except Exception as e:  # noqa: BLE001
            logger.exception("Job {} lỗi", name)
            if on_error is not None:
                try:
                    await on_error(f"Job {name} lỗi: {type(e).__name__}: {e}")
                except Exception:  # noqa: BLE001
                    logger.exception("Không gửi được cảnh báo job lỗi")

    return run


async def job_derivatives(ex: Any) -> None:
    async with session_scope() as s:
        symbols = await repo.universe_symbols(s)
    if not symbols:
        symbols = await refresh_live_universe(ex)
    await snapshot_derivatives(ex, symbols)


async def job_daily(ex: Any, after: Job | None = None) -> None:
    symbols = await refresh_live_universe(ex)
    await history.sync_tail(sorted(set(symbols) | {history.BTC}), history.ALL_TFS)
    if after is not None:
        await after()


def create_scheduler(
    ex: Any,
    after_daily: Job | None = None,
    watchdog: Job | None = None,
    daily_report: Job | None = None,
    on_error: OnError | None = None,
) -> AsyncIOScheduler:
    """`after_daily`: gọi sau khi cập nhật universe hằng ngày (vd đổi danh sách WebSocket)."""
    settings = get_settings()
    cfg = settings.data
    scheduler = AsyncIOScheduler(timezone="UTC")
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 60}
    scheduler.add_job(
        _guard("phái sinh", lambda: job_derivatives(ex), on_error),
        "interval",
        minutes=cfg.derivatives_interval_min,
        next_run_time=utcnow(),  # chạy ngay khi khởi động
        id="derivatives",
        **common,
    )
    scheduler.add_job(
        _guard("hằng ngày", lambda: job_daily(ex, after_daily), on_error),
        "cron",
        hour=cfg.universe_refresh_utc.hour,
        minute=cfg.universe_refresh_utc.minute,
        id="daily",
        **common,
    )
    if watchdog is not None:
        scheduler.add_job(
            _guard("watchdog", watchdog, on_error), "interval", minutes=1, id="watchdog", **common
        )
    if daily_report is not None:
        t = settings.bot.daily_report_local
        scheduler.add_job(
            _guard("báo cáo ngày", daily_report, on_error),
            "cron",
            hour=t.hour,
            minute=t.minute,
            timezone=settings.tz_display,
            id="daily_report",
            **common,
        )
    return scheduler
