"""Entrypoint: `python -m app`.

Chạy trong một tiến trình:
- Scheduler: OI/funding mỗi vài phút, universe + nến hằng ngày.
- Live: WebSocket nến 15m + mark price → Position Monitor + Signal Engine (paper).
- Bot Telegram (long polling) nếu đã cấu hình TELEGRAM_BOT_TOKEN; không có token thì chỉ ghi log.
"""

import asyncio
import contextlib
import signal

from loguru import logger

from app import __version__
from app.bot.app import create_bot, create_dispatcher, make_sender
from app.bot.outbox import Outbox, TelegramNotifier
from app.config import get_settings
from app.data.exchange import create_exchange
from app.live.runner import LiveApp
from app.log import setup_logging
from app.notify import LogNotifier
from app.scheduler import create_scheduler
from app.storage.db import get_engine
from app.storage.enums import Timeframe
from app.strategies.base import SignalCandidate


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
    token = settings.telegram_bot_token.get_secret_value()
    chat_id = settings.telegram_allowed_chat_id
    bot = dp = outbox = None
    if token and chat_id:
        bot = create_bot(token)
        outbox = Outbox(make_sender(bot, chat_id))
        notifier = TelegramNotifier(outbox, lambda: live.settings, lambda s, p: live.decimals(s, p))
    else:
        logger.warning("Thiếu TELEGRAM_BOT_TOKEN/TELEGRAM_ALLOWED_CHAT_ID → chỉ ghi log")
        notifier = LogNotifier()
    live = LiveApp(settings, notifier)
    if isinstance(notifier, TelegramNotifier):

        async def signal_chart(signal_id: int, c: SignalCandidate) -> bytes | None:
            title = f"[{c.side.value}] {c.symbol} · 1H · #{signal_id}"
            try:
                return await live.chart_png(c.symbol, Timeframe.H1, c.levels, title)
            except Exception:  # noqa: BLE001 — lỗi vẽ chart không được chặn tin tín hiệu
                logger.exception("Lỗi vẽ chart {}", c.symbol)
                return None

        notifier.chart_fn = signal_chart

    async def job_error(text: str) -> None:
        await notifier.system_alert(text, urgent=True)

    scheduler = create_scheduler(
        ex, after_daily=live.refresh_universe, watchdog=live.watchdog.check,
        daily_report=live.daily_report, on_error=job_error,
    )  # fmt: skip
    scheduler.start()
    logger.info("Scheduler đã chạy: {}", ", ".join(j.id for j in scheduler.get_jobs()))
    polling = None
    try:
        await live.start()
        if bot is not None:
            outbox.start()
            dp = create_dispatcher(chat_id, live=live)
            polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
            await notifier.system_alert(
                f"Bot đã khởi động (v{__version__}), quét {len(live.engine.universe)} cặp"
            )
        await stop.wait()
    finally:
        logger.info("Đang dừng...")
        scheduler.shutdown(wait=False)
        if polling is not None:
            await dp.stop_polling()
            await outbox.stop()
            await bot.session.close()
        await live.stop()
        await ex.close()
        await get_engine().dispose()


def main() -> None:
    setup_logging(get_settings().log_level)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
