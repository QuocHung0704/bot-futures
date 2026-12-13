from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest

from app.config import UniverseCfg
from app.data.derivatives import build_snapshot_rows
from app.data.universe import point_in_time_universe, rank_live_universe, spread_pct


def _market(sym_id: str, **kw: object) -> dict:
    base = sym_id.removesuffix("USDT")
    m = {
        "id": sym_id,
        "symbol": f"{base}/USDT:USDT",
        "base": base,
        "quote": "USDT",
        "settle": "USDT",
        "swap": True,
        "linear": True,
        "active": True,
        "info": {"contractType": "PERPETUAL", "onboardDate": "1569398400000"},
    }
    m.update(kw)
    return m


def test_spread_pct() -> None:
    assert spread_pct(99.95, 100.05) == pytest.approx(0.1)
    assert spread_pct(None, 100) is None
    assert spread_pct(101, 100) is None


def test_rank_live_universe_filters_and_ranks() -> None:
    cfg = UniverseCfg(top_n_by_volume=2, min_volume_24h_usd=10_000_000, max_spread_pct=0.05)
    markets = [
        _market("BTCUSDT"),
        _market("ETHUSDT"),
        _market("SOLUSDT"),
        _market("WIDEUSDT"),  # spread quá lớn
        _market("LOWUSDT"),  # volume thấp
        _market("OLDUSDT", active=False),  # ngừng giao dịch
        _market("XAUUSDT", info={"contractType": "TRADIFI_PERPETUAL"}),
    ]
    vol = {"BTC": 9e9, "ETH": 5e9, "SOL": 1e9, "WIDE": 8e9, "LOW": 1e6, "OLD": 9e9, "XAU": 9e9}
    tickers = {f"{k}/USDT:USDT": {"quoteVolume": v} for k, v in vol.items()}
    bids_asks = {f"{k}/USDT:USDT": {"bid": 99.99, "ask": 100.01} for k in vol}
    bids_asks["WIDE/USDT:USDT"] = {"bid": 99, "ask": 101}

    rows = rank_live_universe(markets, tickers, bids_asks, cfg, "binanceusdm")
    by = {r["symbol"]: r for r in rows}
    assert set(by) == {"BTCUSDT", "ETHUSDT", "SOLUSDT", "WIDEUSDT", "LOWUSDT"}
    assert [r["symbol"] for r in rows][:2] == ["BTCUSDT", "WIDEUSDT"]  # xếp theo volume
    # top 2 trong các cặp ĐỦ điều kiện: BTC, ETH (WIDE bị loại vì spread)
    assert {s for s, r in by.items() if r["in_universe"]} == {"BTCUSDT", "ETHUSDT"}
    assert by["BTCUSDT"]["listed_at"] == datetime(2019, 9, 25, 8, 0, tzinfo=UTC)


def _daily(symbol: str, start: date, days: int, volume: float) -> pd.DataFrame:
    t0 = pd.Timestamp(start, tz="UTC")
    return pd.DataFrame(
        {
            "symbol": symbol,
            "open_time": [t0 + pd.Timedelta(days=i) for i in range(days)],
            "quote_volume": volume,
        }
    )


def test_point_in_time_universe_no_look_ahead() -> None:
    # AAA mạnh trong tháng 1; BBB chỉ bùng nổ từ 1/2 → snapshot tháng 2 KHÔNG được có BBB.
    daily = pd.concat(
        [
            _daily("AAAUSDT", date(2025, 1, 1), 59, 50e6),
            _daily("BBBUSDT", date(2025, 1, 1), 31, 1e6),
            _daily("BBBUSDT", date(2025, 2, 1), 28, 900e6),
        ]
    )
    snap = point_in_time_universe(
        daily, [date(2025, 2, 1), date(2025, 3, 1)], top_n=5, min_volume_usd=20e6, window_days=30
    )
    feb = snap[snap["month"] == date(2025, 2, 1)]
    mar = snap[snap["month"] == date(2025, 3, 1)]
    assert list(feb["symbol"]) == ["AAAUSDT"]
    assert list(mar["symbol"]) == ["BBBUSDT", "AAAUSDT"]
    assert list(mar["rank"]) == [1, 2]


def test_point_in_time_requires_enough_history() -> None:
    # Coin mới niêm yết 5 ngày trước tháng → chưa đủ nửa cửa sổ, chưa được vào.
    daily = _daily("NEWUSDT", date(2025, 1, 27), 5, 500e6)
    snap = point_in_time_universe(daily, [date(2025, 2, 1)], 5, 20e6, 30)
    assert snap.empty


def test_build_snapshot_rows() -> None:
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    funding = {
        "BTC/USDT:USDT": {
            "markPrice": 50000.5,
            "fundingRate": 0.0001,
            "fundingTimestamp": int((ts + timedelta(hours=8)).timestamp() * 1000),
        }
    }
    rows = build_snapshot_rows(
        ts,
        ["BTCUSDT", "MISSINGUSDT"],
        {"BTCUSDT": "BTC/USDT:USDT"},
        funding,
        {"BTCUSDT": 2.0, "MISSINGUSDT": None},
    )
    btc, missing = rows
    assert btc["funding_rate"] == Decimal("0.0001")
    assert btc["open_interest_usd"] == Decimal("100001.0")
    assert btc["next_funding_at"] == ts + timedelta(hours=8)
    assert missing["mark_price"] is None and missing["open_interest_usd"] is None
