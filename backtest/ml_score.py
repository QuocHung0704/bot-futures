"""Mô hình chấm xác suất chạm +kR trước SL cho setup — đánh giá WALK-FORWARD theo tháng.

Đầu vào: setups.csv từ `python -m backtest.entry_quality` (đặc trưng + nhãn win_*).
Mỗi tháng M: huấn luyện trên mọi setup có tín hiệu trước đầu tháng M − `embargo` (kết quả các
setup đó đã biết), rồi dự báo setup của tháng M. Như vậy MỌI dự báo đều là out-of-sample.

    python -m backtest.ml_score --data backtest/results/<...>_entry_quality_universe/setups.csv
    python -m backtest.ml_score --data ... --target win_1.5r

Báo cáo: winrate thực tế theo ngưỡng xác suất (toàn kỳ, và riêng phần sau mốc chia 70/30),
độ ổn định theo tháng, độ quan trọng của đặc trưng.
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

LABELS = ("win_0.5r", "win_1r", "win_1.5r", "win_2r")
NON_FEATURES = {"symbol", "signal_time", "mfe_r", "stopped", "passed_filters", *LABELS}


def feature_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c not in NON_FEATURES]


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Chuẩn hoá kiểu dữ liệu đặc trưng (bool/chuỗi → số)."""
    out = df.copy()
    out["signal_time"] = pd.to_datetime(out["signal_time"], utc=True)
    out["side"] = (out["side"] == "LONG").astype(int)  # 1 = LONG, 0 = SHORT
    for c in feature_columns(out):
        if out[c].dtype == bool or out[c].dtype == object:
            out[c] = out[c].map({True: 1, False: 0, "True": 1, "False": 0}).astype(float)
    return out


def make_model(seed: int = 0) -> HistGradientBoostingClassifier:
    # Cây nông + học chậm + điều chuẩn: tránh học thuộc nhiễu (tín hiệu yếu, dữ liệu nhiều nhiễu)
    return HistGradientBoostingClassifier(
        max_depth=3, learning_rate=0.03, max_iter=300, min_samples_leaf=200,
        l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
        random_state=seed,
    )  # fmt: skip


def walk_forward(
    df: pd.DataFrame, target: str, min_train_months: int = 6, embargo_days: int = 1
) -> pd.DataFrame:
    """Dự báo out-of-sample cho từng tháng; trả về df các tháng được dự báo + cột `proba`."""
    feats = feature_columns(df)
    months = df["signal_time"].dt.tz_localize(None).dt.to_period("M")
    uniq = sorted(months.unique())
    preds = []
    for m in uniq[min_train_months:]:
        start = m.start_time.tz_localize("UTC")
        train = df[df["signal_time"] < start - pd.Timedelta(days=embargo_days)]
        test = df[months == m]
        if len(train) < 2000 or test.empty:
            continue
        model = make_model().fit(train[feats], train[target])
        preds.append(test.assign(proba=model.predict_proba(test[feats])[:, 1]))
    return pd.concat(preds) if preds else df.iloc[0:0].assign(proba=np.nan)


def threshold_table(pred: pd.DataFrame, target: str, months: int) -> pd.DataFrame:
    rows = []
    for q in (0.0, 0.5, 0.7, 0.8, 0.9, 0.95):
        thr = pred["proba"].quantile(q) if q else 0.0
        g = pred[pred["proba"] >= thr]
        rows.append({"top": f"{1 - q:.0%}", "ngưỡng p": round(thr, 3), "setup": len(g),
                     "setup/tháng": round(len(g) / months, 1),
                     "winrate": g[target].mean(), "p TB": g["proba"].mean()})  # fmt: skip
    return pd.DataFrame(rows)


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m backtest.ml_score", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    p.add_argument("--data", required=True, type=Path)
    p.add_argument("--target", default="win_1r", choices=LABELS)
    p.add_argument("--split", default="2026-05-04", help="mốc chia 70/30 để báo cáo riêng")
    args = p.parse_args()

    df = prepare(pd.read_csv(args.data))
    pred = walk_forward(df, args.target)
    if pred.empty:
        print("Không đủ dữ liệu")
        return
    n_months = pred["signal_time"].dt.tz_localize(None).dt.to_period("M").nunique()
    base = pred[args.target].mean()
    print(f"\n=== {args.target}: dự báo walk-forward {n_months} tháng, {len(pred)} setup ===")
    print(
        f"Winrate nền (mọi setup): {base:.1%} | "
        f"AUC: {roc_auc_score(pred[args.target], pred['proba']):.3f}"
    )
    fmt = {"winrate": "{:.1%}".format, "p TB": "{:.1%}".format}
    print("\nToàn kỳ dự báo:")
    print(threshold_table(pred, args.target, n_months).to_string(index=False, formatters=fmt))
    late = pred[pred["signal_time"] >= pd.Timestamp(args.split, tz="UTC")]
    late_m = late["signal_time"].dt.tz_localize(None).dt.to_period("M").nunique()
    print(f"\nRiêng sau {args.split} ({late_m} tháng):")
    print(threshold_table(late, args.target, max(late_m, 1)).to_string(index=False, formatters=fmt))

    # Ổn định theo tháng: top 10% mỗi tháng
    pred["month"] = pred["signal_time"].dt.tz_localize(None).dt.to_period("M").astype(str)
    top = pred[pred["proba"] >= pred["proba"].quantile(0.9)]
    by_m = top.groupby("month")[args.target].agg(["mean", "count"])
    print("\nTop 10% theo tháng (winrate, số setup):")
    print(" ".join(f"{m[2:]}:{r['mean']:.0%}({int(r['count'])})" for m, r in by_m.iterrows()))
    print(f"Tháng có winrate top 10% ≥ {base:.0%}: {(by_m['mean'] >= base).mean():.0%}")

    # Độ quan trọng: mô hình cuối trên toàn bộ dữ liệu, xếp theo mức giảm AUC khi xáo trộn
    from sklearn.inspection import permutation_importance

    feats = feature_columns(df)
    cut = df["signal_time"].quantile(0.8)
    tr, te = df[df["signal_time"] < cut], df[df["signal_time"] >= cut]
    model = make_model().fit(tr[feats], tr[args.target])
    imp = permutation_importance(model, te[feats], te[args.target], scoring="roc_auc",
                                 n_repeats=5, random_state=0)  # fmt: skip
    order = np.argsort(imp.importances_mean)[::-1][:12]
    print("\nĐặc trưng quan trọng nhất (giảm AUC khi xáo trộn):")
    for i in order:
        print(f"  {feats[i]:24s} {imp.importances_mean[i]:+.4f}")


if __name__ == "__main__":
    main()
