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
