"""Entrypoint: `python -m app`.

Chạy trong một tiến trình:
- Scheduler: OI/funding mỗi vài phút, universe + nến hằng ngày.
- Live: WebSocket nến 15m + mark price → Position Monitor + Signal Engine (paper).
Thông báo hiện ghi log (LogNotifier); Telegram được nối ở nhánh bot.
"""

import asyncio
import contextlib
import signal

from loguru import logger

from app import __version__
from app.config import get_settings
from app.data.exchange import create_exchange
from app.live.runner import LiveApp
from app.log import setup_logging
from app.notify import LogNotifier
from app.scheduler import create_scheduler
from app.storage.db import get_engine


async def run() -> None:
    settings = get_settings()
    logger.info(
        "BotFuturesTrend v{} | sàn={} | chế độ={} | rủi ro={}% | top {} cặp",
        __version__,
        settings.exchange,
        settings.mode.value,
        settings.risk.risk_pct,
        settings.universe.top_n_by_volume,
    )
    if not settings.telegram_bot_token.get_secret_value():
        logger.warning("Chưa cấu hình TELEGRAM_BOT_TOKEN")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows không hỗ trợ add_signal_handler → dựa vào KeyboardInterrupt.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    ex = create_exchange()
    live = LiveApp(settings, LogNotifier())
    scheduler = create_scheduler(ex, after_daily=live.refresh_universe)
    scheduler.start()
    logger.info("Scheduler đã chạy: {}", ", ".join(j.id for j in scheduler.get_jobs()))
    try:
        await live.start()
        await stop.wait()
    finally:
        logger.info("Đang dừng...")
        scheduler.shutdown(wait=False)
        await live.stop()
        await ex.close()
        await get_engine().dispose()


def main() -> None:
    setup_logging(get_settings().log_level)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
