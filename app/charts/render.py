"""Vẽ ảnh chart PNG (mplfinance) cho tin tín hiệu và lệnh /chart.

Nến + EMA nhanh/giữa/chậm; nếu có kế hoạch lệnh: vùng entry tô màu, đường SL, TP1–TP3 và
mức vô hiệu. Trục thời gian theo giờ Việt Nam. Hàm thuần, chạy được trong thread.
"""

import io
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")  # không cần màn hình (chạy trên server)

import matplotlib.pyplot as plt  # noqa: E402
import mplfinance as mpf  # noqa: E402
import pandas as pd  # noqa: E402

from app.config import IndicatorsCfg  # noqa: E402
from app.indicators.core import ema  # noqa: E402
from app.strategies.base import Levels  # noqa: E402

STYLE = mpf.make_mpf_style(
    base_mpf_style="nightclouds",
    marketcolors=mpf.make_marketcolors(
        up="#26a69a", down="#ef5350", wick="inherit", edge="inherit", volume="in"
    ),  # fmt: skip
    gridstyle=":",
    rc={"font.size": 9},
)
EMA_COLORS = ("#f6c343", "#42a5f5", "#ab47bc")


def _level_labels(levels: Levels, merge_pct: float = 0.15) -> list[tuple[float, str]]:
    """Nhãn các mức giá; gộp các mức cách nhau < merge_pct % để chữ không chồng lên nhau."""
    raw = [(levels.sl, "SL"), (levels.invalidation_level, "Vô hiệu"), (levels.tp1, "TP1"),
           (levels.tp2, "TP2"), (levels.tp3, "TP3")]  # fmt: skip
    out: list[tuple[float, str]] = []
    for y, name in sorted((p for p in raw if p[0] is not None), key=lambda p: p[0]):
        if out and abs(y - out[-1][0]) / y * 100 < merge_pct:
            out[-1] = (out[-1][0], f"{out[-1][1]} / {name}")
        else:
            out.append((y, name))
    return [(y, f"{name} {y:.6g}") for y, name in out]


def render_chart(
    candles: pd.DataFrame,
    title: str,
    ema_lengths: tuple[int, int, int] = IndicatorsCfg().ema,
    levels: Levels | None = None,
    bars: int = 120,
    tz: str = "Asia/Ho_Chi_Minh",
) -> bytes:
    """`candles`: cột open_time (UTC), open, high, low, close, volume. Trả về PNG bytes.

    EMA được tính trên toàn bộ dữ liệu truyền vào rồi mới cắt `bars` nến cuối (đủ warmup).
    """
    df = candles.copy()
    for n in ema_lengths:
        df[f"ema{n}"] = ema(df["close"], n)
    df = df.tail(bars)
    df.index = pd.DatetimeIndex(df["open_time"]).tz_convert(ZoneInfo(tz)).tz_localize(None)
    ohlc = df[["open", "high", "low", "close", "volume"]].rename(columns=str.capitalize)

    adds = [
        mpf.make_addplot(df[f"ema{n}"], color=c, width=1.0)
        for n, c in zip(ema_lengths, EMA_COLORS, strict=True)
        if df[f"ema{n}"].notna().any()
    ]
    kwargs: dict = {"addplot": adds} if adds else {}  # mplfinance không nhận addplot=None
    if levels is not None:
        lines = [levels.sl, levels.tp1, levels.tp2, levels.invalidation_level]
        colors = ["#ef5350", "#66bb6a", "#43a047", "#ffa726"]
        styles = ["-", "--", "--", ":"]
        if levels.tp3 is not None:
            lines.append(levels.tp3)
            colors.append("#2e7d32")
            styles.append("--")
        kwargs["hlines"] = {"hlines": lines, "colors": colors, "linestyle": styles,
                            "linewidths": 1.0}  # fmt: skip
        kwargs["fill_between"] = {"y1": levels.entry_low, "y2": levels.entry_high,
                                  "alpha": 0.25, "color": "#fdd835"}  # fmt: skip
        lo = min(df["low"].min(), *lines)
        hi = max(df["high"].max(), *lines)
        pad = (hi - lo) * 0.05
        kwargs["ylim"] = (lo - pad, hi + pad)

    fig, axes = mpf.plot(
        ohlc, type="candle", style=STYLE, volume=True,
        figsize=(10, 6), title=title, returnfig=True, tight_layout=True,
        datetime_format="%d/%m %H:%M", xrotation=0, **kwargs,
    )  # fmt: skip
    legend = [f"EMA{n}" for n in ema_lengths if df[f"ema{n}"].notna().any()]
    if legend:
        axes[0].legend(axes[0].lines[: len(legend)], legend, loc="upper left", fontsize=8)
    if levels is not None:
        for y, label in _level_labels(levels):
            axes[0].annotate(
                label, xy=(0.995, y), xycoords=("axes fraction", "data"), ha="right",
                va="center", fontsize=8, color="white",
                bbox={"boxstyle": "round,pad=0.2", "fc": "#212121", "ec": "none", "alpha": 0.8},
            )  # fmt: skip
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    return buf.getvalue()
