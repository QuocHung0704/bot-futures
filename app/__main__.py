"""Entrypoint: `python -m app`.

Hiện chỉ nạp cấu hình và ghi log khởi động; các service (collector, signal engine,
position monitor, scheduler, Telegram bot) sẽ được nối vào đây ở các giai đoạn sau.
"""

from loguru import logger

from app import __version__
from app.config import get_settings
from app.log import setup_logging


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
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
    logger.info("Khung dự án sẵn sàng; chưa có service nào được bật.")


if __name__ == "__main__":
    main()
