# Nhật ký backtest

Ghi lại mỗi lượt thử: cấu hình, kết quả, kết luận. Kết quả chi tiết (trades.csv, summary.json) ở `backtest/results/` (không commit). Mọi con số sau phí taker 0.05%, trượt giá 0.05%/chiều, funding giả định 0.01%/8h. Walk-forward: in-sample = 70% thời gian đầu.

## 2026-12-13 — Trend pullback, balanced, BTC/ETH/SOL, 2024-12-01 → 2026-12-13

Chỉ 3 cặp (dữ liệu toàn universe chưa tải xong) → mẫu nhỏ, chỉ để định hướng.

| Biến thể | Lệnh | Winrate | E (R) | PF | E in-sample | E out-of-sample |
| --- | --- | --- | --- | --- | --- | --- |
| Ban đầu: cắt khi 15m đóng dưới đáy thấp nhất từ lúc khớp | 662 | 26.6% | −0.235 | 0.50 | −0.233 | −0.238 |
| Không cắt theo cấu trúc | 475 | 47.2% | −0.231 | 0.64 | −0.259 | −0.180 |
| **B**: cắt theo đáy swing 15m hình thành sau khi khớp (mặc định mới) | 645 | 34.1% | −0.220 | 0.57 | −0.232 | −0.199 |
| B + `sl.min_atr.balanced=1.0` | 623 | 33.7% | −0.158 | 0.65 | −0.142 | −0.185 |
| B + `sl.min_atr.balanced=1.5` | 595 | 32.8% | −0.118 | 0.69 | −0.108 | −0.135 |
| B + `sl.min_atr.balanced=2.0` | 577 | 29.5% | −0.089 | 0.73 | −0.085 | −0.097 |
| B + `filters.max_cost_r=0.1` | 196 | 32.7% | −0.069 | 0.79 | +0.024 | −0.308 (55 lệnh) |
| B + min SL 1.5 + max cost 0.1 | 225 | 33.8% | −0.043 | 0.86 | +0.045 | −0.279 (61 lệnh) |
| Không cắt + min SL 1.5 | 398 | 49.5% | −0.153 | 0.73 | −0.171 | −0.119 |

Kết luận:
- Chi phí là vấn đề lớn khi SL hẹp: SL < 0.75 ATR(1H) tốn ~0.25R/lệnh và còn lỗ trước phí. Nới SL tối thiểu cải thiện đều (−0.22 → −0.09R) nhưng chưa dương.
- Lọc chi phí cho in-sample dương nhưng out-of-sample rất âm trên ít lệnh → không bền, không dùng.
- Luật cắt "nến 1H đóng dưới EMA giữa" nằm ngay cạnh vùng vào lệnh (pullback về EMA34–EMA89) nên cắt rất nhiều lệnh (cắt 316–424/600). Cần thử phiên bản chỉ cắt khi thủng swing tạo setup.
- Hạng A không tốt hơn hạng B → bảng điểm chưa có giá trị phân loại.
- Chưa biến thể nào qua cổng (+0.2R out-of-sample). Cần chạy trên toàn universe trước khi chỉnh thêm.

## 2026-12-13 — Thử tăng winrate, BTC/ETH/SOL (cùng khoảng thời gian)

Tham số mới (mặc định tắt = SPEC gốc): `exits.cut_15m_swing`, `exits.cut_1h_ema_mid`, `exits.cut_1h_swing`; `strategies.trend_pullback.require_1d_trend`, `require_btc_trend`, `require_ema_and_fib`, `macd_trigger_only`, `require_reclaim_ema_fast`.

Vòng 1 — luật cắt lệnh:

| Biến thể | Lệnh | WR | E | IS E | OOS E |
| --- | --- | --- | --- | --- | --- |
| B (mặc định) | 645 | 34.1% | −0.220 | −0.232 | −0.199 |
| bỏ cắt theo EMA giữa 1H | 633 | 36.3% | −0.222 | −0.232 | −0.206 |
| chỉ cắt khi 1H thủng swing | 475 | 45.9% | −0.238 | −0.273 | −0.170 |
| min SL 1.5 | 595 | 32.8% | −0.118 | −0.108 | −0.135 |
| min SL 1.5 + chỉ cắt khi 1H thủng swing (**nền vòng 2**) | 427 | 44.5% | −0.150 | −0.171 | −0.108 |

Vòng 2 — từng điều kiện trên nền:

| Thay đổi | Lệnh | WR | E | IS E | OOS E |
| --- | --- | --- | --- | --- | --- |
| nền | 427 | 44.5% | −0.150 | −0.171 | −0.108 |
| 1D cùng xu hướng | 217 | 47.9% | −0.128 | −0.113 | −0.161 |
| BTC cùng xu hướng | 385 | 43.6% | −0.161 | −0.175 | −0.135 |
| chạm cả EMA và Fib | 294 | 46.9% | −0.162 | −0.198 | −0.094 |
| chỉ trigger MACD | 327 | 48.6% | −0.084 | −0.060 | −0.126 |
| nến trigger đóng lại trên EMA nhanh 1H | 338 | 49.1% | −0.090 | −0.096 | −0.079 |
| ADX ≥ 25 | 364 | 44.8% | −0.114 | −0.112 | −0.119 |
| điểm ≥ 80 | 153 | 44.4% | −0.174 | −0.074 | −0.392 |
| TP1 0.7R chốt 50% | 475 | 52.0% | −0.142 | −0.159 | −0.111 |
| TP1 0.5R chốt 50% | 521 | 58.2% | −0.135 | −0.129 | −0.146 |

Vòng 3 — kết hợp:

| Tổ hợp | Lệnh | WR | E | IS E | OOS E |
| --- | --- | --- | --- | --- | --- |
| MACD + reclaim | 252 | 52.4% | −0.024 | +0.029 | −0.110 |
| + ADX25 | 212 | 50.9% | −0.029 | +0.061 | −0.163 |
| + ADX25 + 1D | 99 | 54.5% | +0.028 | +0.115 | −0.181 (29 lệnh) |
| MACD + reclaim, TP1 0.7R | 273 | 58.2% | −0.062 | −0.027 | −0.115 |
| + ADX25 + 1D, TP1 0.7R | 104 | 60.6% | −0.026 | +0.059 | −0.219 (32 lệnh) |

Kết luận:
- Winrate tăng được rõ (34% → 52–60%) nhờ: chỉ cắt khi thủng swing 1H, nến trigger đóng lại trên EMA nhanh 1H, chỉ trigger MACD, TP1 gần hơn.
- Expectancy in-sample lên dương khi thêm bộ lọc, nhưng out-of-sample xấu đi → overfit trên mẫu nhỏ. Chưa tổ hợp nào qua cổng.
- Cải thiện cả IS lẫn OOS so với nền: "nến trigger đóng lại trên EMA nhanh 1H". TP1 gần hơn tăng winrate, giữ nguyên expectancy.
- Phải kiểm chứng trên toàn universe (462 cặp) trước khi sửa SPEC.

## 2026-12-13 — Chất lượng điểm vào trên TOÀN universe (462 cặp, point-in-time)

`python -m backtest.entry_quality` — 33.594 setup thô Trend pullback, 2024-12 → 2026-12. Thắng = chạm +kR trước SL (SL của strategy), trong 24h; SL và mục tiêu cùng nến → thua; chưa trừ phí. In-sample = trước 2026-05-04.

| Nhóm | Số setup | +1R IS | +1R OOS | +1.5R IS | +1.5R OOS |
| --- | --- | --- | --- | --- | --- |
| Tất cả | 33.594 | 46.9% | 46.2% | 33.3% | 33.5% |
| Pullback sâu: giá dưới EMA nhanh 1H ≥ 0.15 ATR | 13.460 | 48.6% | 48.4% | 34.5% | 35.5% |
| + RSI 1H ≤ 44 | 5.950 | 49.2% | 48.7% | 36.0% | 35.7% |
| + BB width 15m ≤ 0.022 | 2.703 | 51.6% | 50.5% | 37.6% | 38.2% |
| LONG | 10.895 | 43.4% | 44.4% | 31.5% | 33.1% |
| SHORT | 22.699 | 48.5% | 47.2% | 34.1% | 33.7% |
| Hạng A (điểm ≥ 80) | 3.164 | 46.2% | 47.1% | 34.9% | 34.5% |
| Giá đóng trên EMA nhanh 1H ("reclaim") | 16.545 | 45.7% | 44.4% | 32.3% | 31.8% |

Kết luận:
- Winrate 1R:1R của setup ≈ 46–47%, rất ổn định giữa IS/OOS → gần như không có lợi thế hướng (hoà vốn trước phí = 50%).
- Từng đặc trưng chỉ nâng tối đa ~2.7 điểm %; ghép tốt nhất (pullback sâu + RSI thấp + BB hẹp) đạt ~51%, khoảng 110 setup/tháng.
- "Reclaim EMA nhanh" trông tốt trên 3 cặp nhưng XẤU HƠN trên toàn universe (44.4% OOS) → bài học: không chỉnh luật trên mẫu nhỏ.
- Điểm số/hạng không dự báo được kết quả.
- LONG kém hơn SHORT rõ rệt trong giai đoạn này (thị trường giảm) → phụ thuộc trạng thái thị trường.
- Muốn winrate ≥ 55–60% ở TP ≥ 1R cần thay đổi bản chất setup/đặc trưng, không chỉ lọc thêm.

## 2026-12-13 — Mô hình ML chấm xác suất +1R (walk-forward theo tháng)

`python -m backtest.ml_score --data <setups.csv toàn universe>` — HistGradientBoosting (cây nông, điều chuẩn mạnh), mỗi tháng huấn luyện trên dữ liệu trước tháng đó (đệm 1 ngày), 19 tháng dự báo, 25.343 setup.

| Chọn setup theo xác suất | Setup/tháng | Winrate +1R (toàn kỳ dự báo) | Winrate +1R (sau 2026-05-04) |
| --- | --- | --- | --- |
| Tất cả | 1.334 | 46.9% | 46.2% |
| Top 50% | 667 | 50.8% | 49.9% |
| Top 30% | 400 | 51.9% | 50.8% |
| Top 10% | 133 | 50.5% | 48.0% |
| Top 5% | 67 | 49.4% | 45.7% |

- AUC 0.55 → đặc trưng hiện có gần như không dự báo được hướng. Mô hình tự tin quá mức ở nhóm xác suất cao (p TB 55–57% nhưng thực tế 46–50%).
- Top 10% theo tháng dao động 37%–61% → không ổn định.
- Đặc trưng quan trọng nhất: khoảng SL theo ATR (SL hẹp → +1R gần → dễ chạm) và hướng lệnh — không phải lợi thế dự báo thật.
- Kết luận: với dữ liệu giá/khối lượng của setup này, trần winrate ở TP 1R ≈ 51–52%. Muốn cao hơn cần THÔNG TIN MỚI (OI/funding/thanh lý lịch sử, order book) hoặc setup khác về bản chất.
