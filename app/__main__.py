"""Entrypoint: `python -m app`.

Hiện chạy scheduler thu thập dữ liệu (OI/funding mỗi vài phút, universe + nến hằng ngày).
Signal engine, position monitor, Telegram bot sẽ được nối vào đây ở các giai đoạn sau.
"""

import asyncio
import contextlib
import signal

from loguru import logger

from app import __version__
from app.config import get_settings
from app.data.exchange import create_exchange
from app.log import setup_logging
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
    scheduler = create_scheduler(ex)
    scheduler.start()
    logger.info("Scheduler đã chạy: {}", ", ".join(j.id for j in scheduler.get_jobs()))
    try:
        await stop.wait()
    finally:
        logger.info("Đang dừng...")
        scheduler.shutdown(wait=False)
        await ex.close()
        await get_engine().dispose()


def main() -> None:
    setup_logging(get_settings().log_level)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
