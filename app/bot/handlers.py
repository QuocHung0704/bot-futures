"""Lệnh Telegram (SPEC §11). `live` (LiveApp) được truyền qua dispatcher workflow data."""

from datetime import timedelta
from typing import TYPE_CHECKING

import pandas as pd
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message
from sqlalchemy import select

from app import __version__, runtime_settings
from app.bot.formatter import fp
from app.data.timeframes import utcnow
from app.signals import service
from app.storage.db import session_scope
from app.storage.enums import Timeframe
from app.storage.models import Signal
from backtest.metrics import summarize

if TYPE_CHECKING:
    from app.live.runner import LiveApp

router = Router(name="commands")

DISCLAIMER = (
    "⚠️ Đây là gợi ý kỹ thuật, không phải lời khuyên đầu tư. Mọi ngưỡng cần kiểm chứng "
    "bằng backtest; tự chịu trách nhiệm khi vào lệnh."
)
HELP = (
    "/status — tình trạng hệ thống\n"
    "/active — lệnh đang mở và R hiện tại\n"
    "/stats [7d|30d] — thống kê kết quả\n"
    "/chart BTCUSDT 1h — ảnh chart (15m, 1h, 4h, 1d)\n"
    "/pause, /resume — tạm dừng / bật lại gửi tín hiệu\n"
    "/settings — xem cài đặt; đổi: <code>/settings mode high_winrate</code>, "
    "<code>/settings risk 0.5</code>, <code>/settings minscore 75</code>, "
    "<code>/settings exclude PEPEUSDT</code>, <code>/settings include PEPEUSDT</code>"
)


def _td(d: timedelta) -> str:
    h, rem = divmod(int(d.total_seconds()), 3600)
    return f"{h // 24}d {h % 24}h {rem // 60}m" if h >= 24 else f"{h}h {rem // 60}m"


@router.message(Command("start", "help"))
async def cmd_start(message: Message, live: "LiveApp") -> None:
    paper = "\n🧪 Đang ở chế độ THỬ NGHIỆM (paper)." if live.settings.bot.paper_mode else ""
    await message.answer(
        f"<b>BotFuturesTrend</b> v{__version__} — tín hiệu futures USDT-M.{paper}\n\n"
        f"{HELP}\n\n{DISCLAIMER}"
    )


@router.message(Command("status"))
async def cmd_status(message: Message, live: "LiveApp") -> None:
    st = live.status()
    last = st["last_candle_close"]
    lag = (
        "–"
        if last is None
        else f"{(pd.Timestamp(utcnow()) - last).total_seconds() / 60:.0f} phút trước"
    )
    s = live.settings
    await message.answer(
        "<b>Tình trạng</b>\n"
        f"Chạy được: {_td(st['uptime'])}\n"
        f"WebSocket: {'🟢 kết nối' if st['ws_connected'] else '🔴 mất kết nối'}\n"
        f"Đang quét: {st['universe']} cặp (theo dõi {st['symbols']})\n"
        f"Nến 15m mới nhất: {lag}\n"
        f"Lệnh đang mở: {st['open_trades']}\n"
        f"Gửi tín hiệu: {'⏸ tạm dừng' if st['paused'] else '▶️ đang bật'}\n"
        f"Chế độ: {s.mode.value} · rủi ro {s.risk.risk_pct:g}% · điểm tối thiểu {s.min_score}"
    )


@router.message(Command("active"))
async def cmd_active(message: Message, live: "LiveApp") -> None:
    trades = sorted(live.monitor.trades.values(), key=lambda t: t.signal_id)
    if not trades:
        await message.answer("Không có lệnh nào đang mở.")
        return
    lines = ["<b>Lệnh đang mở</b>"]
    for t in trades:
        r = live.monitor.current_r(t.signal_id)
        mark = live.monitor.marks.get(t.symbol)
        d = live.decimals(t.symbol, mark or t.state.levels.entry_price)
        lines.append(
            f"#{t.signal_id} {t.symbol} {t.side.value} · {t.state.state.value}"
            f" · giá {fp(mark, d)}" + ("" if r is None else f" · {r:+.2f}R")
        )
    await message.answer("\n".join(lines))


@router.message(Command("chart"))
async def cmd_chart(message: Message, command: CommandObject, live: "LiveApp") -> None:
    args = (command.args or "").split()
    if not args:
        await message.answer("Cú pháp: /chart BTCUSDT 1h")
        return
    symbol = args[0].upper()
    if not symbol.endswith("USDT"):
        symbol += "USDT"
    try:
        tf = Timeframe(args[1].lower()) if len(args) > 1 else Timeframe.H1
    except ValueError:
        await message.answer("Khung hợp lệ: 15m, 1h, 4h, 1d")
        return
    trade = next((t for t in live.monitor.trades.values() if t.symbol == symbol), None)
    levels = trade.state.levels if trade else None
    title = f"{symbol} · {tf.value.upper()}" + (f" · #{trade.signal_id}" if trade else "")
    png = await live.chart_png(symbol, tf, levels, title)
    if png is None:
        await message.answer(f"Chưa có dữ liệu nến cho {symbol}.")
        return
    await message.answer_photo(BufferedInputFile(png, f"{symbol}_{tf.value}.png"))


@router.message(Command("pause"))
async def cmd_pause(message: Message, live: "LiveApp") -> None:
    await live.set_runtime("paused", True)
    await message.answer("⏸ Đã tạm dừng gửi tín hiệu mới (lệnh đang mở vẫn được theo dõi).")


@router.message(Command("resume"))
async def cmd_resume(message: Message, live: "LiveApp") -> None:
    await live.set_runtime("paused", False)
    await message.answer("▶️ Đã bật lại gửi tín hiệu.")


@router.message(Command("settings"))
async def cmd_settings(message: Message, command: CommandObject, live: "LiveApp") -> None:
    args = (command.args or "").split()
    keys = {"mode": "mode", "risk": "risk_pct", "minscore": "min_score"}
    try:
        if len(args) == 2 and args[0] in ("exclude", "include"):
            sym = args[1].upper()
            async with session_scope() as s:
                ok = await runtime_settings.set_excluded(s, sym, args[0] == "exclude")
            if not ok:
                await message.answer(f"Không tìm thấy cặp {sym}.")
                return
            await live.refresh_universe()
            await message.answer(
                f"Đã {'loại trừ' if args[0] == 'exclude' else 'bỏ loại trừ'} {sym}."
            )
            return
        if len(args) == 2 and args[0] in keys:
            await live.set_runtime(
                keys[args[0]], runtime_settings.parse_value(keys[args[0]], args[1])
            )
        elif args:
            await message.answer("Sai cú pháp.\n\n" + HELP)
            return
    except ValueError as e:
        await message.answer(f"Giá trị không hợp lệ: {e}")
        return
    s = live.settings
    async with session_scope() as sess:
        excluded = await runtime_settings.excluded_symbols(sess)
    await message.answer(
        "<b>Cài đặt</b>\n"
        f"Chế độ: {s.mode.value}\n"
        f"Rủi ro mỗi lệnh: {s.risk.risk_pct:g}%\n"
        f"Điểm tối thiểu: {s.min_score}\n"
        f"Coin loại trừ: {', '.join(excluded) or 'không có'}"
    )


async def stats_frame(days: int) -> pd.DataFrame:
    since = utcnow() - timedelta(days=days)
    async with session_scope() as s:
        rows = (await s.execute(select(Signal).where(Signal.created_at >= since))).scalars().all()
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
        ],  # fmt: skip
        columns=[
            "signal_time",
            "fill_time",
            "exit_time",
            "state",
            "result_r",
            "tp1_hit",
            "setup",
            "mode",
        ],  # fmt: skip
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message, command: CommandObject, live: "LiveApp") -> None:
    arg = (command.args or "30d").strip().lower().rstrip("d")
    days = int(arg) if arg.isdigit() else 30
    df = await stats_frame(days)
    closed = df[df["exit_time"].notna() & df["result_r"].notna()]
    s = summarize(closed, live.settings.risk.risk_pct) if len(closed) else {}
    lines = [f"<b>Thống kê {days} ngày</b>", f"Tín hiệu: {len(df)} · đã đóng: {len(closed)}"]
    if s.get("trades"):
        lines += [
            f"Winrate: {s['winrate']:.1%} · chạm TP1: {s['tp1_rate']:.1%}",
            f"Thắng TB {s['avg_win_r']:+.2f}R · thua TB {s['avg_loss_r']:+.2f}R",
            f"Expectancy: {s['expectancy_r']:+.3f}R · PF {s['profit_factor']:.2f}",
            f"Tổng: {s['total_r']:+.2f}R · DD {s['max_dd_r']:.2f}R",
        ]
        for (setup, mode), g in closed[closed["fill_time"].notna()].groupby(["setup", "mode"]):
            gs = summarize(g, live.settings.risk.risk_pct)
            if gs.get("trades"):
                lines.append(f"· {setup}/{mode}: {gs['trades']} lệnh, WR {gs['winrate']:.0%}, "
                             f"E {gs['expectancy_r']:+.2f}R")  # fmt: skip
    if live.settings.bot.paper_mode:
        lines.append("🧪 Kết quả paper trading.")
    await message.answer("\n".join(lines))


@router.message(Command("signal"))
async def cmd_signal(message: Message, command: CommandObject) -> None:
    """/signal 12 — xem lịch sử một tín hiệu."""
    if not (command.args or "").strip().isdigit():
        await message.answer("Cú pháp: /signal &lt;id&gt;")
        return
    sid = int(command.args)
    async with session_scope() as s:
        sig = await s.get(Signal, sid)
        events = await service.signal_events(s, sid) if sig else []
    if sig is None:
        await message.answer(f"Không có tín hiệu #{sid}.")
        return
    lines = [f"<b>#{sid} {sig.symbol} {sig.side}</b> · {sig.state} · {sig.score} điểm"]
    for e in events:
        lines.append(f"{e.created_at:%d/%m %H:%M} UTC · {e.from_state or '–'} → {e.to_state}")
    if sig.result_r is not None:
        lines.append(f"Kết quả: {float(sig.result_r):+.2f}R")
    await message.answer("\n".join(lines))
