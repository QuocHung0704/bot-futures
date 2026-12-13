"""Universe: danh sách cặp được quét.

- Live: top N USDT perpetual theo volume 24h hiện tại, lọc volume tối thiểu và spread.
- Backtest (point-in-time): top N của từng tháng, chỉ dùng volume TRƯỚC ngày đầu tháng.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
from loguru import logger

from app.config import UniverseCfg, get_settings
from app.data.timeframes import to_utc
from app.storage import repositories as repo
from app.storage.db import session_scope
from app.storage.enums import SymbolStatus


def is_tradable_perpetual(market: dict[str, Any], quote: str = "USDT") -> bool:
    """Hợp đồng perpetual tuyến tính, ký quỹ bằng `quote`, đang giao dịch."""
    return bool(
        market.get("swap")
        and market.get("linear")
        and market.get("quote") == quote
        and market.get("settle") == quote
        and market.get("active")
        and market.get("info", {}).get("contractType") == "PERPETUAL"
    )


def spread_pct(bid: float | None, ask: float | None) -> float | None:
    """Chênh lệch bid/ask theo % giá giữa."""
    if not bid or not ask or ask < bid:
        return None
    return (ask - bid) / ((ask + bid) / 2) * 100


def rank_live_universe(
    markets: list[dict[str, Any]],
    tickers: dict[str, dict[str, Any]],
    bids_asks: dict[str, dict[str, Any]],
    cfg: UniverseCfg,
    exchange_id: str,
) -> list[dict[str, Any]]:
    """Xếp hạng mọi cặp perpetual theo volume 24h → các dòng cho bảng `symbols`.

    `in_universe` = True cho top N cặp đủ điều kiện (volume ≥ ngưỡng, spread ≤ ngưỡng).
    """
    rows: list[dict[str, Any]] = []
    for m in markets:
        if not is_tradable_perpetual(m, cfg.quote):
            continue
        t = tickers.get(m["symbol"], {})
        ba = bids_asks.get(m["symbol"], {})
        onboard = m.get("info", {}).get("onboardDate")
        rows.append(
            {
                "symbol": m["id"],
                "exchange": exchange_id,
                "base": m["base"],
                "quote": m["quote"],
                "status": SymbolStatus.ACTIVE.value,
                "volume_24h_usd": float(t.get("quoteVolume") or 0),
                "spread_pct": spread_pct(ba.get("bid"), ba.get("ask")),
                "listed_at": datetime.fromtimestamp(int(onboard) / 1000, UTC) if onboard else None,
            }
        )
    rows.sort(key=lambda r: r["volume_24h_usd"], reverse=True)
    picked = 0
    for i, r in enumerate(rows, start=1):
        r["volume_rank"] = i
        eligible = (
            r["volume_24h_usd"] >= cfg.min_volume_24h_usd
            and r["spread_pct"] is not None
            and r["spread_pct"] <= cfg.max_spread_pct
        )
        r["in_universe"] = eligible and picked < cfg.top_n_by_volume
        picked += r["in_universe"]
    return rows


def point_in_time_universe(
    daily: pd.DataFrame,
    months: list[date],
    top_n: int,
    min_volume_usd: float,
    window_days: int,
) -> pd.DataFrame:
    """Top N theo volume trung bình/ngày trong `window_days` ngày NGAY TRƯỚC mỗi tháng.

    `daily`: cột symbol, open_time (UTC), quote_volume. Cần dữ liệu ≥ nửa cửa sổ để
    tránh coin vừa niêm yết vài ngày đã lọt top. Không dùng dữ liệu từ tháng đó trở đi.
    """
    out = []
    for month in months:
        end = pd.Timestamp(to_utc(month))
        start = end - pd.Timedelta(days=window_days)
        win = daily[(daily["open_time"] >= start) & (daily["open_time"] < end)]
        stats = win.groupby("symbol")["quote_volume"].agg(["mean", "count"])
        stats = stats[(stats["count"] >= window_days // 2) & (stats["mean"] >= min_volume_usd)]
        top = stats.sort_values("mean", ascending=False).head(top_n)
        for rank, (symbol, row) in enumerate(top.iterrows(), start=1):
            out.append(
                {
                    "month": month,
                    "symbol": symbol,
                    "rank": rank,
                    "avg_quote_volume_usd": float(row["mean"]),
                }
            )
    return pd.DataFrame(out, columns=["month", "symbol", "rank", "avg_quote_volume_usd"])


async def refresh_live_universe(ex: Any) -> list[str]:
    """Cập nhật bảng `symbols` từ sàn; trả về danh sách symbol trong universe."""
    settings = get_settings()
    markets = list((await ex.load_markets(reload=True)).values())
    perps = [m["symbol"] for m in markets if is_tradable_perpetual(m, settings.universe.quote)]
    tickers = await ex.fetch_tickers(perps)
    bids_asks = await ex.fetch_bids_asks(perps)
    rows = rank_live_universe(markets, tickers, bids_asks, settings.universe, ex.id)
    async with session_scope() as s:
        await repo.upsert_symbols(s, rows)
        delisted = await repo.mark_delisted(s, [r["symbol"] for r in rows])
    universe = [r["symbol"] for r in rows if r["in_universe"]]
    logger.info(
        "Universe: {} cặp perpetual, {} trong universe, {} chuyển delisted",
        len(rows),
        len(universe),
        delisted,
    )
    return universe


def snapshot_window_start(first_month: date, window_days: int) -> datetime:
    return to_utc(first_month) - timedelta(days=window_days)
