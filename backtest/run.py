"""CLI backtest: `python -m backtest.run --setup trend_pullback --mode balanced --from 2024-12-01`.

Tuỳ chọn:
    --to 2026-12-01            mặc định: hôm nay
    --symbols BTCUSDT,ETHUSDT  bỏ qua universe point-in-time, chỉ chạy các cặp này
    --slippage 0.1             % mỗi chiều (mặc định costs.slippage_pct[0])
    --ema 34,100,200           kiểm tra độ bền (SPEC §14: EMA89 → EMA80/EMA100)
    --no-structure-exits       tắt cắt lệnh khi phá cấu trúc
    --workers 6                số tiến trình song song
    --set sl.min_atr.balanced=1.5 --set filters.max_cost_r=0.1   ghi đè tham số bất kỳ
Kết quả lưu ở backtest/results/<thời điểm>_<setup>_<mode>/ (trades.csv, summary.json).
"""

import argparse
import asyncio
import json
import os
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from loguru import logger

from app.config import Settings, get_settings
from app.log import setup_logging
from app.storage.db import get_engine
from app.storage.enums import Mode
from backtest.engine import run_backtest
from backtest.metrics import breakdown, summarize, walk_forward_split

RESULTS = Path(__file__).parent / "results"
SETUPS = ("trend_pullback",)


def build_settings(args: argparse.Namespace) -> Settings:
    base = get_settings()
    update: dict = {"mode": Mode(args.mode)}
    if args.ema:
        ema = tuple(int(x) for x in args.ema.split(","))
        update["indicators"] = base.indicators.model_copy(update={"ema": ema})
    if args.no_structure_exits:
        update["backtest"] = base.backtest.model_copy(update={"structure_exits": False})
    settings = base.model_copy(update=update)
    return apply_overrides(settings, args.set or [])


def apply_overrides(settings: Settings, items: list[str]) -> Settings:
    """Ghi đè tham số theo đường dẫn chấm, vd "sl.min_atr.balanced=1.5" (giá trị dạng JSON)."""
    if not items:
        return settings
    data = settings.model_dump()
    for item in items:
        key, _, raw = item.partition("=")
        *path, last = key.strip().split(".")
        node = data
        for part in path:
            node = node[part]
        if last not in node:
            raise SystemExit(f"Không có tham số {key}")
        try:
            node[last] = json.loads(raw)
        except json.JSONDecodeError:
            node[last] = raw
    return Settings.model_validate(data)


def _fmt(s: dict) -> str:
    if not s.get("trades"):
        return f"{s.get('signals', 0)} tín hiệu, 0 lệnh khớp"
    return (
        f"{s['trades']:>5} lệnh | winrate {s['winrate']:6.1%} | TP1 {s['tp1_rate']:6.1%} | "
        f"E {s['expectancy_r']:+.3f}R | PF {s['profit_factor']:.2f} | "
        f"thắng TB {s['avg_win_r']:+.2f}R thua TB {s['avg_loss_r']:+.2f}R | "
        f"DD {s['max_dd_r']:.1f}R ({s['max_dd_pct']:.1f}%) | "
        f"chuỗi thua {s['longest_losing_streak']}"
    )


def report(trades: pd.DataFrame, settings: Settings, start: date, end: date) -> dict:
    risk = settings.risk.risk_pct
    start_ts, end_ts = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    split = start_ts + (end_ts - start_ts) * settings.backtest.walk_forward_split
    parts = walk_forward_split(trades, split)
    summary = {
        "all": summarize(trades, risk),
        "in_sample": summarize(parts["in_sample"], risk),
        "out_of_sample": summarize(parts["out_of_sample"], risk),
        "split_time": split.isoformat(),
    }
    print("\n=== KẾT QUẢ BACKTEST (sau phí, trượt giá, funding) ===")
    print(f"Toàn bộ      : {_fmt(summary['all'])}")
    print(f"In-sample    : {_fmt(summary['in_sample'])}  (trước {split:%Y-%m-%d})")
    print(f"Out-of-sample: {_fmt(summary['out_of_sample'])}")
    if summary["all"].get("trades"):
        print(f"Trạng thái cuối: {summary['all']['by_state']}")
        filled = trades[trades["fill_time"].notna()].copy()
        filled["quarter"] = (
            pd.to_datetime(filled["signal_time"], utc=True)
            .dt.tz_localize(None)
            .dt.to_period("Q")
            .astype(str)
        )
        for by in ("side", "grade", "quarter"):
            b = breakdown(filled, by, risk)
            cols = [
                by,
                "trades",
                "winrate",
                "tp1_rate",
                "expectancy_r",
                "profit_factor",
                "max_dd_r",
            ]
            print(f"\n--- Theo {by} ---")
            print(b[cols].to_string(index=False, float_format=lambda x: f"{x:.3f}"))

    oos = summary["out_of_sample"]
    gate = settings.backtest.gate_expectancy_r
    passed = oos.get("trades", 0) >= 100 and oos.get("expectancy_r", -1) >= gate
    summary["gate_passed"] = bool(passed)
    print(
        f"\nCổng giai đoạn 1 (out-of-sample: expectancy ≥ +{gate}R và ≥ 100 lệnh): "
        f"{'QUA' if passed else 'CHƯA QUA'}"
    )
    return summary


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m backtest.run", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    p.add_argument("--setup", default="trend_pullback", choices=SETUPS)
    p.add_argument("--mode", default="balanced", choices=[m.value for m in Mode])
    p.add_argument("--from", dest="start", default=None, help="YYYY-MM-DD")
    p.add_argument("--to", dest="end", default=None, help="YYYY-MM-DD")
    p.add_argument("--symbols")
    p.add_argument("--slippage", type=float)
    p.add_argument("--ema", help="vd 34,100,200")
    p.add_argument("--no-structure-exits", action="store_true")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="ghi đè tham số")
    p.add_argument("--label", default="", help="nhãn thêm vào tên thư mục kết quả")
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = p.parse_args()

    settings = build_settings(args)
    setup_logging(settings.log_level)
    start = date.fromisoformat(args.start) if args.start else settings.data.history_start
    end = date.fromisoformat(args.end) if args.end else datetime.now().date()
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None

    async def go() -> pd.DataFrame:
        try:
            return await run_backtest(settings, start, end, symbols, args.slippage, args.workers)
        finally:
            await get_engine().dispose()

    trades = asyncio.run(go())
    summary = report(trades, settings, start, end)

    label = f"_{args.label}" if args.label else ""
    out = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}_{args.setup}_{args.mode}{label}"
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    meta = {
        "args": vars(args),
        "ema": list(settings.indicators.ema),
        "structure_exits": settings.backtest.structure_exits,
        "slippage_pct": args.slippage or settings.costs.slippage_pct[0],
    }
    (out / "summary.json").write_text(
        json.dumps(meta | summary, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
    )
    logger.info("Đã lưu kết quả: {}", out)


if __name__ == "__main__":
    main()
