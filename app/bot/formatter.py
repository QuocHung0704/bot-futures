"""Định dạng tin nhắn Telegram theo mẫu SPEC §11 (HTML parse mode, giờ Việt Nam)."""

import html
import math
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from app.signals.lifecycle import TradeEvent
from app.storage.enums import Side
from app.strategies.base import SignalCandidate

PAPER_LINE = "🧪 <b>[THỬ NGHIỆM]</b> chưa qua backtest — không vào lệnh thật"
SETUP_NAMES = {"trend_pullback": "Trend Pullback", "breakout_retest": "Breakout Retest",
               "squeeze_breakout": "Squeeze Breakout", "chase": "Lệnh đuổi"}  # fmt: skip


def price_decimals(price: float, tick: float | None = None) -> int:
    """Số chữ số thập phân: theo tick size của sàn nếu có, nếu không thì theo độ lớn giá."""
    if tick:
        return max(0, -math.floor(math.log10(tick) + 1e-9))
    if price <= 0:
        return 4
    return max(0, 4 - math.floor(math.log10(price)))  # ~5 chữ số có nghĩa


def fp(x: float | None, decimals: int) -> str:
    """Giá có dấu phẩy ngăn nghìn, vd 3,120.0."""
    return "–" if x is None else f"{x:,.{decimals}f}"


def local_time(t: datetime, tz: str) -> str:
    return t.astimezone(ZoneInfo(tz)).strftime("%H:%M %d/%m")


def signal_message(signal_id: int, c: SignalCandidate, settings: Settings, decimals: int) -> str:
    L, tp = c.levels, settings.tp_profile
    s = 1 if c.side is Side.LONG else -1
    r = L.risk
    sl_pct = (L.sl - L.entry_price) / L.entry_price * 100
    pos_x = c.risk_pct / 100 / (r / L.entry_price)  # giá trị vị thế / vốn
    d = lambda x: fp(x, decimals)  # noqa: E731
    tp_lines = [
        f"TP1:   {d(L.tp1)}  ({tp.tp1_r:g}R)  chốt {tp.tp1_close:.0%}, dời SL về hoà vốn",
        f"TP2:   {d(L.tp2)}  ({tp.tp2_r:g}R)"
        + (f"  chốt {tp.tp2_close:.0%}" if tp.tp2_close else ""),
    ]
    trail = f"trailing EMA{settings.tp.trailing.ema} {settings.tp.trailing.timeframe.value.upper()}"
    if L.tp3 is not None:
        tp_lines.append(f"TP3:   {d(L.tp3)}  ({tp.tp3_r:g}R)  {trail}")
    else:
        tp_lines.append(f"Còn lại: {trail}")
    inv_dir = "dưới" if s > 0 else "trên"
    reasons = c.reasons or {}
    why = [f"ADX 4H {reasons.get('adx_4h', '?')}", f"RSI 1H {reasons.get('rsi_1h', '?')}"]
    if reasons.get("pullback_ema"):
        why.append("pullback về vùng EMA 1H")
    if reasons.get("pullback_fib"):
        why.append("chạm vùng Fibonacci")
    why.append("MACD 15m đổi chiều" if reasons.get("trigger") == "macd" else "nến engulfing 15m")

    head = (
        f"<b>[{c.side.value}] {c.symbol}</b> · {SETUP_NAMES.get(c.setup.value, c.setup.value)}"
        f" · {c.score} điểm (hạng {c.grade.value}) · #{signal_id}"
    )
    body = "\n".join([
        f"Entry: {d(L.entry_low)} – {d(L.entry_high)}  (giữa vùng {d(L.entry_price)})",
        f"SL:    {d(L.sl)}  ({sl_pct:+.2f}%, 1R = {d(r)})",
        *tp_lines,
    ])  # fmt: skip
    lines = [
        PAPER_LINE if settings.bot.paper_mode else None,
        head,
        "Khung: 4H xu hướng / 1H setup / 15m kích hoạt",
        "",
        f"<pre>{html.escape(body)}</pre>",
        f"Mức vô hiệu: nến 15m đóng {inv_dir} {d(L.invalidation_level)}",
        "",
        f"Rủi ro {c.risk_pct:g}%: giá trị vị thế ≈ {pos_x:.2f} × vốn",
        f"Lý do: {html.escape(', '.join(why))}",
        f"Hiệu lực: {settings.entry.expiry_1h_candles} nến 1H "
        f"(tới {local_time(c.expires_at, settings.tz_display)})",
    ]
    return "\n".join(x for x in lines if x is not None)


def event_message(
    signal_id: int, symbol: str, side: str, ev: TradeEvent, r: float | None, decimals: int
) -> str:
    """Tin cập nhật trạng thái (reply vào tin tín hiệu gốc)."""
    p = fp(ev.price, decimals)
    tag = f"{symbol} {side} · #{signal_id}"
    r_txt = "" if r is None else f" · {r:+.2f}R"
    match ev.kind:
        case "fill":
            return f"✅ Đã khớp entry {p} — {tag}"
        case "tp1":
            return f"🎯 Chạm TP1 {p}: chốt {ev.fraction:.0%}, dời SL về hoà vốn — {tag}{r_txt}"
        case "tp2":
            return f"🎯 Chạm TP2 {p}: chốt {ev.fraction:.0%}, bật trailing — {tag}{r_txt}"
        case "tp3" | "trail":
            return (
                f"🏁 Đóng lệnh ở {p} ({'TP3' if ev.kind == 'tp3' else 'trailing'}) — {tag}{r_txt}"
            )
        case "stop":
            return f"⛔ Dính SL {p} — {tag}{r_txt}"
        case "cut":
            return (
                f"🚨 <b>[CẮT LỆNH NGAY]</b> {tag}\n"
                f"Lý do: phá cấu trúc, giá {p}{r_txt}\n"
                "Hành động: đóng toàn bộ vị thế bằng lệnh market"
            )
        case "cancel":
            return (
                f"🚫 <b>[HỦY LỆNH]</b> {tag}\n"
                f"Lý do: nến 15m đóng qua mức vô hiệu ({p}) trước khi khớp entry\n"
                "Hành động: huỷ lệnh limit đang chờ, không vào lệnh"
            )
        case "expire":
            return f"⌛ Hết hạn, chưa khớp entry — {tag}"
    return f"{ev.kind}: {ev.from_state.value} → {ev.to_state.value} {p} — {tag}"
