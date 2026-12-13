"""Khởi tạo bot aiogram: chỉ phản hồi TELEGRAM_ALLOWED_CHAT_ID, long polling."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BufferedInputFile, TelegramObject
from loguru import logger

from app.bot.handlers import router


class AllowedChatMiddleware(BaseMiddleware):
    """Bỏ qua mọi cập nhật không đến từ chat được phép (SPEC §11, bảo mật)."""

    def __init__(self, allowed_chat_id: int | None) -> None:
        self.allowed = allowed_chat_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        chat = getattr(event, "chat", None) or getattr(
            getattr(event, "message", None), "chat", None
        )
        if self.allowed is None or chat is None or chat.id != self.allowed:
            logger.warning("Bỏ qua cập nhật từ chat {}", getattr(chat, "id", None))
            return None
        return await handler(event, data)


def create_bot(token: str) -> Bot:
    return Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def create_dispatcher(allowed_chat_id: int | None, **workflow: Any) -> Dispatcher:
    dp = Dispatcher(**workflow)
    mw = AllowedChatMiddleware(allowed_chat_id)
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.include_router(router)
    return dp


def make_sender(
    bot: Bot, chat_id: int
) -> Callable[[str, int | None, bytes | None], Awaitable[int]]:
    """Hàm gửi cho Outbox: ảnh + caption nếu có ảnh, ngược lại tin văn bản."""

    async def send(text: str, reply_to: int | None, photo: bytes | None) -> int:
        kw: dict[str, Any] = {"reply_to_message_id": reply_to} if reply_to else {}
        if photo:
            if len(text) <= 1024:
                msg = await bot.send_photo(chat_id, BufferedInputFile(photo, "chart.png"),
                                           caption=text, **kw)  # fmt: skip
                return msg.message_id
            await bot.send_photo(chat_id, BufferedInputFile(photo, "chart.png"), **kw)
        msg = await bot.send_message(chat_id, text, **kw)
        return msg.message_id

    return send
