"""Chụp dữ liệu phái sinh định kỳ: mark price, funding rate, open interest."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from loguru import logger

from app.data.timeframes import utcnow
from app.storage import repositories as repo
from app.storage.db import session_scope

OI_CONCURRENCY = 5


def _dec(x: float | str | None) -> Decimal | None:
    """float → Decimal theo dạng chuỗi ngắn nhất (0.0001 thay vì 0.000100000000000000002...)."""
    return None if x is None else Decimal(str(x))


def build_snapshot_rows(
    ts: datetime,
    symbol_ids: list[str],
    id_to_ccxt: dict[str, str],
    funding: dict[str, dict[str, Any]],
    open_interest: dict[str, float | None],
) -> list[dict[str, Any]]:
    """Ghép funding/mark price và OI thành các dòng cho `derivatives_snapshots` (hàm thuần).

    Binance chỉ trả OI theo số coin → OI USD = OI × mark price.
    """
    rows = []
    for sid in symbol_ids:
        fr = funding.get(id_to_ccxt.get(sid, ""), {})
        mark = _dec(fr.get("markPrice"))
        oi = _dec(open_interest.get(sid))
        next_ts = fr.get("fundingTimestamp")
        rows.append(
            {
                "symbol": sid,
                "ts": ts,
                "mark_price": mark,
                "open_interest": oi,
                "open_interest_usd": oi * mark if oi is not None and mark else None,
                "funding_rate": _dec(fr.get("fundingRate")),
                "next_funding_at": datetime.fromtimestamp(next_ts / 1000, UTC) if next_ts else None,
            }
        )
    return rows


async def snapshot_derivatives(ex: Any, symbol_ids: list[str]) -> int:
    """Lấy funding/mark (1 request cho mọi cặp) + OI từng cặp, ghi DB. Trả về số dòng ghi."""
    if not symbol_ids:
        return 0
    markets = await ex.load_markets()
    id_to_ccxt = {m["id"]: m["symbol"] for m in markets.values() if m.get("swap")}
    ts = utcnow().replace(second=0, microsecond=0)

    funding = await ex.fetch_funding_rates([id_to_ccxt[s] for s in symbol_ids if s in id_to_ccxt])

    sem = asyncio.Semaphore(OI_CONCURRENCY)

    async def one_oi(sid: str) -> tuple[str, float | None]:
        if sid not in id_to_ccxt:
            return sid, None
        async with sem:
            try:
                oi = await ex.fetch_open_interest(id_to_ccxt[sid])
                return sid, oi.get("openInterestAmount")
            except Exception as e:  # noqa: BLE001 — một cặp lỗi không chặn cả lượt
                logger.warning("Không lấy được OI {}: {}", sid, e)
                return sid, None

    open_interest = dict(await asyncio.gather(*(one_oi(s) for s in symbol_ids)))
    rows = build_snapshot_rows(ts, symbol_ids, id_to_ccxt, funding, open_interest)
    async with session_scope() as s:
        await repo.insert_derivatives(s, rows)
    logger.info("Phái sinh: ghi {} cặp lúc {:%H:%M} UTC", len(rows), ts)
    return len(rows)
