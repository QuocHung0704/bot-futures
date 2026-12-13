# Đặc tả: BotFuturesTrend (Futures Signal Bot)

Bản đặc tả để triển khai, rút từ tài liệu thiết kế "Bot Telegram tín hiệu Futures — Phân tích kỹ thuật, kiến trúc & triển khai". Các ngưỡng là điểm xuất phát, phải được kiểm chứng và chỉnh bằng backtest. Mọi con số trong mẫu tin nhắn chỉ là minh hoạ.

Ký hiệu: R = khoảng cách entry → SL (1R). ATR(tf) = ATR(14) trên khung tf; **"ATR" không ghi khung = ATR(1H)** (khung setup). Luật viết cho LONG; SHORT đảo chiều toàn bộ.

---

## 1. Mục tiêu

- Expectancy sau phí ≥ **+0.2R** mỗi lệnh là điều kiện bắt buộc của mọi setup và mọi chế độ.
- Winrate mục tiêu: chế độ `balanced` 55–65%, chế độ `high_winrate` 70–80%.
- Định nghĩa **thắng**: tổng R của mọi phần đã chốt, sau phí, > 0. Lệnh chạm TP1 rồi bị SL hoà vốn vẫn là thắng. Bot báo riêng tỉ lệ chạm TP1.

Winrate tối thiểu để hoà vốn (lỗ trung bình 1R, chi phí ~0.1R/lệnh):

| Lãi TB lệnh thắng | Chưa phí | Có phí |
| --- | --- | --- |
| 0.5R | 66.7% | 73.3% |
| 0.8R | 55.6% | 61.1% |
| 1R | 50.0% | 55.0% |
| 1.5R | 40.0% | 44.0% |
| 2R | 33.3% | 36.7% |

Công thức: `W_breakeven = (1 + cost) / (avg_win_R + 1)`.

---

## 2. Dữ liệu và khung thời gian

- Sàn: **Binance USD-M** (ccxt `binanceusdm`). Lịch sử nến cho backtest tải bulk từ data.binance.vision.
- Universe backtest **point-in-time** (tránh survivorship bias): tải nến 1D của mọi cặp USDT perpetual, kể cả đã delist; mỗi tháng M lấy top `top_n_by_volume` theo volume USDT trung bình/ngày trong `universe_window_days` (30) ngày **trước** ngày đầu tháng M, yêu cầu ≥ nửa cửa sổ có dữ liệu và volume ≥ `min_volume_24h_usd`. Lưu ở bảng `universe_snapshots`; backtest tháng M chỉ giao dịch các cặp trong snapshot tháng M. Nến 15m/1h/4h tải cho hợp các cặp từng vào top.
- Bắt đầu lịch sử: `data.history_start` (2024-12-01); tải thêm warmup 7 tháng cho 1D (EMA200 1D) và 2 tháng cho 15m/1h/4h.
- Thu OI/funding/mark price mỗi 5 phút cho universe live (bảng `derivatives_snapshots`) để tích luỹ dữ liệu phái sinh.
- Universe: top 50–100 cặp USDT-M perpetual theo volume 24h, cập nhật mỗi ngày; loại cặp có volume 24h < `min_volume_24h_usd` hoặc spread > `max_spread_pct` (0.05%); tự loại cặp bị delist.
- Khung: **1D** (lọc thêm ở chế độ high_winrate), **4H** (xu hướng), **1H** (setup), **15m** (trigger).
- Dữ liệu: OHLCV qua WebSocket (cờ nến đã đóng), mark price, open interest và funding qua REST định kỳ, BTC luôn được theo dõi.
- Bù nến thiếu bằng REST; kiểm tra timestamp liên tục.

---

## 3. Chỉ báo và tham số

| Chỉ báo | Tham số | Dùng cho |
| --- | --- | --- |
| EMA | **34 / 89 / 200** | Xu hướng (thứ tự, độ dốc), vùng pullback, trailing |
| RSI | 14 | Động lượng trigger, chống mua đỉnh |
| MACD | 12, 26, 9 (histogram) | Trigger |
| ADX | 14 | Trạng thái thị trường |
| ATR | 14 | SL, khoảng cách, nến sốc |
| Bollinger Bands | 20, 2.0; BB width | Squeeze |
| Volume | SMA20; z-score 20 nến | Xác nhận, đột biến |
| OBV, VWAP | — | Xác nhận dòng tiền (tuỳ chọn) |
| Fibonacci retracement | 0.5–0.618 | Vùng pullback |
| Swing high/low | fractal, mặc định 3 nến mỗi bên (tham số) | SL, cấu trúc, mức vô hiệu |
| Funding, OI | — | Điểm phái sinh, cảnh báo |

---

## 4. Setup

Mỗi setup một module trong `app/strategies/`, backtest và đo riêng. Bắt đầu với Trend pullback.

### 4.1 Trend pullback (làm đầu tiên)
- 4H: giá > EMA89, EMA89 > EMA200, ADX ≥ 20.
- 1H: giá hồi về vùng EMA34–EMA89 hoặc Fibonacci 0.5–0.618; RSI hồi về 40–50.
- 15m trigger: MACD histogram chuyển dương hoặc nến engulfing tăng.
- Không vào nếu RSI 1H > 75.

Định nghĩa cụ thể (code: `app/strategies/trend_pullback.py`, tham số `strategies.trend_pullback`):
- "Giá hồi về vùng EMA": trong `pullback_lookback_1h` (3) nến 1H gần nhất có nến với EMA34 > EMA89, low ≤ EMA34 và close ≥ EMA89.
- "Vùng Fibonacci": low chạm vùng 0.5–0.618 của swing 1H gần nhất (swing low → swing high đã xác nhận) và close không thủng vùng.
- "RSI hồi về 40–50": RSI 1H thấp nhất trong 3 nến đó nằm trong [40, 50]. SHORT dùng vùng đối xứng [50, 60] và chặn RSI 1H < 25.
- Trigger "MACD histogram chuyển dương": histogram 15m nến trước ≤ 0, nến này > 0.
- Entry = giá đóng nến trigger; SL đặt sau swing 1H gần nhất (LONG: swing low); mức vô hiệu = chính swing đó.

### 4.2 Breakout-retest
- Phá kháng cự vùng tích luỹ với volume ≥ 1.5 × SMA20 volume, OI tăng; vào khi retest giữ được vùng vừa phá.

### 4.3 Squeeze breakout
- BB width thấp nhất 50 nến, sau đó nến bung cùng hướng xu hướng 4H, có volume xác nhận.

### 4.4 Lệnh đuổi — LONG/SHORT đuổi, entry now
Vào ngay bằng lệnh market, rủi ro **0.5% vốn**. Tắt ở chế độ high_winrate.

| Điều kiện | LONG đuổi | SHORT đuổi |
| --- | --- | --- |
| Xu hướng 4H | Tăng, ADX 4H ≥ 25 và đang tăng | Giảm, ADX 4H ≥ 25 và đang tăng |
| Nến trigger 15m | Đóng trên đỉnh/kháng cự gần nhất, volume ≥ 2 × SMA20 | Đóng dưới đáy/hỗ trợ gần nhất, volume ≥ 2 × SMA20 |
| Phái sinh | OI tăng cùng giá trong 1h; funding < 0.05% | OI tăng khi giá giảm trong 1h; funding > −0.05% |
| Chống đu đỉnh/đáy | Cách EMA34 15m ≤ 2 ATR(15m); RSI 15m ≤ 80 | Cách EMA34 15m ≤ 2 ATR(15m); RSI 15m ≥ 20 |
| BTC | Không giảm quá 1% trong 1h | Không tăng quá 1% trong 1h |
| Điểm tối thiểu | 75 | 75 |
| Entry | Giá đóng nến trigger, market | Như LONG |
| SL | min(đáy nến trigger, vùng vừa phá) − 0.3 ATR(15m) | max(đỉnh nến trigger, vùng vừa phá) + 0.3 ATR(15m) |
| TP | TP1 1R chốt 50% → SL hoà vốn; TP2 2R; còn lại trailing EMA34 15m | Như LONG |
| Mức vô hiệu | Nến 15m đóng lại dưới vùng vừa phá | Nến 15m đóng lại trên vùng vừa phá |

- Hiệu lực 5 phút và trong khoảng entry ± 0.3 ATR(15m); quá thì gửi "Bỏ qua, giá đã chạy".
- Bỏ tín hiệu nếu khoảng cách SL > 1.5 ATR(1H).
- Bỏ qua PENDING, vào thẳng ACTIVE.

---

## 5. Bộ lọc bắt buộc và chấm điểm

### 5.1 Bộ lọc bắt buộc (trượt một điều kiện là bỏ)
1. Volume 24h ≥ `min_volume_24h_usd` (mặc định 20 triệu USD), spread ≤ `max_spread_pct` (mặc định 0.05%).
2. ADX(14) 4H ≥ 20 (high_winrate: ≥ 25).
3. Hướng lệnh trùng xu hướng 4H (high_winrate: thêm 1D cùng hướng và BTC cùng xu hướng).
4. BTC không đi ngược mạnh: với LONG, BTC không giảm quá 2% trong 1 giờ gần nhất.
5. Không nằm trong ±30 phút quanh tin vĩ mô lớn.
6. R:R tới TP2 ≥ `min_rr_tp2` của chế độ (balanced 2.0, high_winrate 1.5 — khớp TP2 của từng chế độ; nếu giữ 2.0 cho high_winrate thì TP2 1.5R sẽ luôn bị loại); khoảng cách SL ≤ 3 ATR.
7. Không có tín hiệu cùng coin, cùng hướng đang mở hoặc trong cooldown (mặc định đề xuất 4 giờ).
8. Không áp dụng chặn RSI > 75 cho lệnh đuổi (có luật riêng).

### 5.2 Bảng điểm (tổng 100)

| Thành phần | Điều kiện đạt tối đa | Điểm |
| --- | --- | --- |
| Sức mạnh xu hướng 4H | EMA 34 > 89 > 200, EMA89 dốc lên, ADX > 25 | 20 |
| Chất lượng vùng vào | Pullback đúng vùng EMA hoặc Fibonacci, cấu trúc HH-HL còn nguyên | 20 |
| Động lượng trigger | RSI hồi từ 40–50, MACD histogram đổi chiều trên 15m | 15 |
| Volume | Nến trigger có volume trên trung bình; nhịp hồi volume thấp | 15 |
| Phái sinh | OI tăng cùng chiều giá, funding không quá cao cùng chiều lệnh | 15 |
| Đồng thuận thị trường | BTC cùng xu hướng, coin mạnh hơn BTC 24h | 10 |
| Khoảng trống tới TP | Không có kháng cự lớn giữa entry và TP2 | 5 |

Điểm con (tham số `scoring.points`):

| Thành phần | Tiêu chí con | Điểm |
| --- | --- | --- |
| Xu hướng 4H (20) | EMA34 > 89 > 200 / EMA89 dốc theo hướng lệnh (so 5 nến trước) / ADX > 25 (8) hoặc 20–25 (4) | 8 / 4 / 8 |
| Vùng vào (20) | chạm vùng EMA / chạm vùng Fibonacci / cấu trúc HH-HL 1H còn nguyên | 8 / 6 / 6 |
| Động lượng (15) | RSI 1H hồi về vùng / MACD đổi chiều (8) hoặc chỉ có engulfing (4) | 7 / 8 |
| Volume (15) | nến trigger ≥ 1.5× SMA20 (8) hoặc > SMA20 (5) / volume TB nhịp hồi 1H < SMA20 | 8 / 7 |
| Phái sinh (15) | OI 4h tăng và giá 4h đi cùng chiều lệnh / funding cùng chiều < 0.01% (7) hoặc < 0.05% (4) | 8 / 7 |
| Thị trường (10) | BTC 4H cùng xu hướng / coin mạnh hơn BTC 24h (SHORT: yếu hơn) | 5 / 5 |
| Khoảng trống (5) | không có swing 1H/4H giữa entry và TP2 (5); vật cản sau TP1 (2) | 5 |

Hạng: ≥ 80 là A, 70–79 là B, < 70 không gửi. Ngưỡng gửi: balanced 70, high_winrate 80, lệnh đuổi 75. Trọng số chỉnh lại theo dữ liệu backtest.

Backtest: API Binance chỉ có OI khoảng 30 ngày gần nhất, nên backtest bỏ thành phần **Phái sinh** và quy điểm về thang 100: `điểm_backtest = điểm_85 × 100 / 85` (`scoring.derivatives_weight = 15`). Chạy thật dùng đủ 7 thành phần.

---

## 6. Entry, SL, TP, khối lượng

| Thông số | `balanced` (mặc định) | `high_winrate` |
| --- | --- | --- |
| Entry | Vùng = giá đóng nến trigger ± 0.2 ATR; hết hạn sau 4 nến 1H | Như balanced |
| SL | Sau swing gần nhất + 0.3 ATR; tối đa 3 ATR | Sau swing + 0.5 ATR; tối thiểu 2 ATR, tối đa 3 ATR |
| TP1 | 1R, chốt 40% | 0.7R, chốt 50% |
| Sau TP1 | SL về hoà vốn | SL về hoà vốn + phí |
| TP2 / TP3 | 2R (chốt 30%) / 3R hoặc kháng cự lớn, trailing EMA34 1H hoặc Chandelier 3 ATR | 1.5R / trailing EMA34 1H |
| Lệnh đuổi | Bật | Tắt |
| Thoát sớm khi cảnh báo Cao | Có | Có |

Khối lượng: `qty = equity × risk_pct / |entry − SL|`. Rủi ro mặc định 1% (lệnh đuổi 0.5%). Đòn bẩy là kết quả, không phải tham số.

---

## 7. Vòng đời tín hiệu (state machine)

| Trạng thái | Chuyển sang khi | Bot gửi |
| --- | --- | --- |
| PENDING | Tín hiệu vừa tạo, giá chưa vào vùng entry | Ảnh chart, entry, SL, TP, mức vô hiệu, điểm, hạng |
| ACTIVE | Giá chạm vùng entry (lệnh đuổi vào thẳng) | Đã khớp |
| TP1_HIT | Chạm TP1 | Gợi ý chốt một phần, dời SL hoà vốn |
| TP2_HIT | Chạm TP2 | Gợi ý chốt thêm, bật trailing |
| CLOSED | Chạm TP3 hoặc trailing stop | Kết quả cuối theo R |
| STOPPED | Chạm SL | −1R (hoặc 0R nếu đã hoà vốn) |
| CANCELLED | Chưa khớp mà cấu trúc bị phá, hoặc trước tin vĩ mô 15 phút | [HỦY LỆNH] ngay |
| CUT | Đã khớp mà cấu trúc bị phá, cảnh báo Khẩn cấp, hoặc phản ứng tin xấu | [CẮT LỆNH NGAY] kèm R nếu cắt |
| EXPIRED | Quá 4 nến 1H chưa khớp (lệnh đuổi: 5 phút) | Hết hạn |

Chuyển hợp lệ: PENDING → ACTIVE | CANCELLED | EXPIRED; ACTIVE → TP1_HIT | STOPPED | CUT; TP1_HIT → TP2_HIT | STOPPED | CUT; TP2_HIT → CLOSED | CUT. Trạng thái cuối: CLOSED, STOPPED, CANCELLED, CUT, EXPIRED. Mọi chuyển trạng thái ghi vào `signal_events`.

---

## 8. Cắt/huỷ lệnh ngay khi phá cấu trúc

Mỗi tín hiệu lưu sẵn `invalidation_level` lúc tạo và in trong tin nhắn đầu tiên.

| Trường hợp | Điều kiện (LONG) | Hành động |
| --- | --- | --- |
| PENDING | Nến 15m đóng dưới swing low 1H tạo nên setup | [HỦY LỆNH] |
| ACTIVE | Nến 15m đóng dưới đáy 15m gần nhất sau entry **và** dưới EMA34 1H | [CẮT LỆNH NGAY] |
| ACTIVE | Nến 1H đóng dưới EMA89 1H hoặc dưới swing low 1H | [CẮT LỆNH NGAY] |
| ACTIVE | BTC đóng nến 1H phá đáy 1H gần nhất, ngược chiều lệnh altcoin | [CẮT LỆNH NGAY] cho mọi LONG altcoin |
| Mọi trạng thái | Nến sốc ngược chiều > 3 ATR(15m), xét ngay trong nến | Gửi ngay, không chờ đóng nến |
| Lệnh đuổi | Nến 15m đóng lại bên kia vùng vừa phá | [CẮT LỆNH NGAY] |

Gửi ngay lập tức:
- Position Monitor kiểm tra mức vô hiệu trước mọi việc khác khi có sự kiện đóng nến.
- Hàng đợi ưu tiên cao nhất, bỏ qua cooldown, anti-spam và gộp tin, luôn bật âm báo.
- Reply vào tin tín hiệu gốc, có inline button **Đã cắt** / **Giữ lệnh**; chưa bấm sau 5 phút thì nhắc lại một lần.
- Kết quả R ghi theo giá lúc gửi cảnh báo.

---

## 9. Cảnh báo bất thường

Chỉ theo dõi tín hiệu ACTIVE.

| Loại | Điều kiện | Mức độ | Gợi ý |
| --- | --- | --- | --- |
| Phá cấu trúc | Mục 8 | Khẩn cấp | Cắt ngay / huỷ lệnh chờ |
| Nến sốc ngược chiều | Nến 15m ngược vị thế > 2 ATR(15m) | Cao | Đóng sớm hoặc giảm 1/2 |
| Volume đột biến ngược chiều | z-score volume > 3 (20 nến), nến ngược chiều | Cao | Kiểm tra tin, siết SL |
| BTC biến động mạnh | BTC ngược chiều > 1.5% trong 15 phút | Cao | Siết SL, không mở lệnh mới |
| OI sụt mạnh | OI giảm > 5% trong 1h khi giá đi ngang/ngược | Trung bình | Phe cùng chiều đang thoát |
| Funding cực đoan | Funding cùng chiều > 0.05%/8h | Trung bình | Rủi ro squeeze, chốt bớt |
| Phân kỳ | Giá đỉnh mới, RSI 1H đỉnh thấp hơn, gần TP | Thấp | Cân nhắc chốt sớm |
| Thanh khoản xấu | Spread > 3 × trung bình hoặc sổ lệnh mỏng đột ngột | Thấp | Tránh vào thêm, dùng limit |

Anti-spam: mức Cao/Trung bình/Thấp gửi tối đa 1 lần mỗi loại mỗi lệnh trong 30 phút, gộp vào một tin. Khẩn cấp không bị giới hạn.

---

## 10. Tin vĩ mô và tin nóng

### 10.1 Tin có lịch (CPI, PPI, NFP, FOMC, phát biểu Chủ tịch Fed)

| Thời điểm | Hành động |
| --- | --- |
| 07:00 giờ VN | Gửi lịch tin quan trọng trong ngày (giờ VN + dự báo) |
| T − 60 phút | Nhắc tin; ngừng tạo tín hiệu mới tới T + 30 phút |
| T − 15 phút | PENDING → [HỦY LỆNH]. ACTIVE lãi ≥ 1R: gợi ý chốt 50% + SL hoà vốn. Lãi < 1R hoặc lỗ: gợi ý giảm 1/2 (high_winrate: đóng hẳn) |
| T (mục tiêu < 1 phút) | Gửi actual vs forecast vs previous, chiều tác động thường gặp, khuyến nghị cho từng lệnh mở |
| T + 1 → T + 15 phút | BTC ngược chiều lệnh > 1% trong 5 phút → [CẮT LỆNH NGAY] lệnh đó |
| T + 30 phút | Mở lại quét, chỉ dùng nến 15m đóng sau T |

Chiều tác động thường gặp (chỉ để cảnh báo, không tự cắt dựa vào đây): CPI/PPI cao hơn dự báo → tiêu cực; thấp hơn → tích cực; NFP cao hơn nhiều → thường tiêu cực; FOMC hawkish → tiêu cực; dovish → tích cực. Quyết định cắt chỉ dựa vào phản ứng giá thực tế.

### 10.2 Tin nóng ngoài lịch
- Nguồn: thông báo của sàn (delist, bảo trì, đổi đòn bẩy), RSS các trang tin crypto lớn, tài khoản chính thức nếu có API phù hợp; đọc bằng httpx + feedparser.
- Lọc: tin nhắc tới coin đang có lệnh, BTC, hoặc từ khoá rủi ro (hack, exploit, delist, SEC, ETF, unlock).
- Có thể dùng LLM tóm tắt và gợi ý tác động, chỉ để tham khảo.
- Coin đang có lệnh dính tin xấu trực tiếp (hack, delist) → [CẮT LỆNH NGAY]; tin chung → cảnh báo Cao.
- Lớp cuối: detector nến sốc và volume đột biến.

### 10.3 Giới hạn
- Nguồn miễn phí trễ từ vài giây tới vài phút; đo độ trễ thực tế trước khi tin vào nguồn nào.
- Bảo vệ chính là giảm rủi ro **trước** tin; spread và trượt giá tăng mạnh quanh tin.

---

## 11. Telegram

- Long polling, chỉ phản hồi `TELEGRAM_ALLOWED_CHAT_ID`.
- Mọi cập nhật của một tín hiệu reply vào tin gốc (lưu `telegram_message_id`).
- Giới hạn khoảng 1 tin/giây mỗi chat (gần đúng): dùng hàng đợi, có mức ưu tiên.

| Lệnh | Chức năng |
| --- | --- |
| /status | Tình trạng hệ thống, số coin đang quét, kết nối sàn |
| /active | Tín hiệu đang chạy và R hiện tại |
| /stats [7d\|30d] | Winrate, tỉ lệ chạm TP1, lãi/lỗ TB theo R, expectancy, profit factor, drawdown theo setup và chế độ |
| /chart BTCUSDT 1h | Ảnh chart kèm chỉ báo |
| /pause, /resume | Tạm dừng / bật lại gửi tín hiệu |
| /settings | Chế độ (balanced/high_winrate), % rủi ro, điểm tối thiểu, coin loại trừ |

### Mẫu tin nhắn

```
[LONG] SOLUSDT · Trend Pullback · 82 điểm (hạng A)
Khung: 4H xu hướng / 1H setup / 15m kích hoạt

Entry: 142.10 – 142.80  (giữa vùng 142.45)
SL:    138.90  (−2.5%, 1R = 3.55)
TP1:   146.00  (1R)  chốt 40%, dời SL về hòa vốn
TP2:   149.55  (2R)  chốt 30%
TP3:   153.10  (3R)  trailing EMA34 1H
Mức vô hiệu: nến 15m đóng dưới 139.50

Rủi ro 1%: giá trị vị thế = 0.4 × vốn
Lý do: ADX 4H 28, pullback về EMA89 1H, OI +3.1%/4h
Hiệu lực: 4 nến 1H
```

```
[LONG ĐUỔI · ENTRY NOW] SOLUSDT · 78 điểm
Phá kháng cự 144.50 trên 15m, volume 2.6x, OI +2.4%/1h

Entry now: 145.20  (hiệu lực 5 phút, trong 144.95 – 145.45)
SL:    143.40  (−1.24%, 1R)
TP1:   147.00  (1R)  chốt 50%, dời SL về hoà vốn
TP2:   148.80  (2R)
Còn lại: trailing EMA34 15m
Cắt ngay nếu: nến 15m đóng dưới 144.50

Rủi ro 0.5%: giá trị vị thế ≈ 0.4 × vốn
```

```
[SHORT ĐUỔI · ENTRY NOW] ETHUSDT · 76 điểm
Phá hỗ trợ 3,135 trên 15m, volume 2.3x, OI +1.8%/1h

Entry now: 3,120.0  (hiệu lực 5 phút, trong 3,112 – 3,128)
SL:    3,156.0  (+1.15%, 1R)
TP1:   3,084.0  (1R)  chốt 50%, dời SL về hoà vốn
TP2:   3,048.0  (2R)
Còn lại: trailing EMA34 15m
Cắt ngay nếu: nến 15m đóng trên 3,135

Rủi ro 0.5%: giá trị vị thế ≈ 0.43 × vốn
```

```
[CẮT LỆNH NGAY] SOLUSDT LONG · tín hiệu #128
Lý do: nến 15m đóng 140.60, dưới đáy gần nhất 141.20 và dưới EMA34 1H
Giá hiện tại: 140.55 · Kết quả nếu cắt ngay: −0.54R
Hành động: đóng toàn bộ vị thế bằng lệnh market
[Đã cắt]  [Giữ lệnh]
```

```
[HỦY LỆNH] SOLUSDT LONG · tín hiệu #128
Lý do: nến 15m đóng 139.30, dưới đáy cấu trúc 1H 139.50 trước khi khớp entry
Hành động: huỷ lệnh limit đang chờ, không vào lệnh
```

```
[TIN VĨ MÔ] CPI Mỹ · 20:30 giờ Việt Nam
Thực tế 3.1% · Dự báo 2.9% · Kỳ trước 3.0%
Đánh giá: cao hơn dự báo, thường tiêu cực cho crypto
BTC 2 phút sau tin: −0.8%

Lệnh đang mở:
- SOLUSDT LONG #128: +0.6R → đóng 50%, dời SL về hoà vốn
- ETHUSDT SHORT #131: +0.9R → giữ, dời SL về hoà vốn
```

---

## 12. Kiến trúc

Modular monolith: một app Python + PostgreSQL + Redis trong docker compose.

| Thành phần | Vai trò |
| --- | --- |
| Data Collector | WebSocket nến + mark price, REST OI/funding; chuẩn hoá, kiểm tra timestamp, bù nến thiếu; phát sự kiện "nến đã đóng" và giá realtime |
| Scheduler / News Monitor | APScheduler: OI/funding định kỳ, lịch vĩ mô, tin nóng, heartbeat, báo cáo ngày |
| Signal Engine | Khi nến đóng: tính chỉ báo đa khung → bộ lọc → chấm điểm → tạo tín hiệu, lưu DB |
| Position Monitor | Theo dõi tín hiệu ACTIVE/PENDING: TP/SL, mức vô hiệu, detector bất thường, phản ứng tin |
| Telegram Bot | Vẽ chart PNG, hàng đợi gửi tin có ưu tiên, reply theo chuỗi, lệnh người dùng |
| Redis | Nến mới nhất, trạng thái lệnh, khoá cooldown |
| PostgreSQL | Lịch sử nến, tín hiệu, sự kiện, kết quả |
| Backtest | Dùng chung `app/strategies/` |

Nguyên tắc: hướng sự kiện (chạy khi nến đóng, không polling); lưu trước, gửi sau.

Triển khai hiện tại (giai đoạn 2):
- WebSocket `wss://fstream.binance.com/market/stream` (URL cũ `/stream` kết nối được nhưng không gửi dữ liệu): `<cặp>@kline_15m` + `!markPrice@arr@1s`. Không có tin trong 30 giây → kết nối lại; sau khi kết nối lại bù nến thiếu bằng REST.
- Nến 1h/4h/1d gộp từ 15m tại máy (không subscribe khung lớn).
- Mỗi mốc 15m: chờ nến các cặp về (tối đa 10 giây) → Position Monitor xét trước → Signal Engine.
- Vòng đời lệnh dùng chung một lõi cho live và backtest (`app/signals/lifecycle.py`); live dùng mark price cho TP/SL.
- Chưa dùng Redis: cooldown/trùng lệnh tra Postgres, trạng thái lệnh trong RAM được dựng lại từ `signal_events` khi khởi động.

### Schema đề xuất

```sql
-- TimescaleDB hypertable
candles(symbol text, timeframe text, open_time timestamptz,
        open, high, low, close, volume, quote_volume numeric,
        PRIMARY KEY (symbol, timeframe, open_time))

-- Bảng phụ trợ
symbols(symbol PK, exchange, base, quote, status, volume_24h_usd, spread_pct,
        volume_rank, in_universe, excluded, listed_at, updated_at)
universe_snapshots(month date, symbol text, rank int, avg_quote_volume_usd numeric,
                   PRIMARY KEY (month, symbol))
derivatives_snapshots(symbol, ts PK, mark_price, open_interest, open_interest_usd,
                      funding_rate, next_funding_at)          -- TimescaleDB hypertable
setup_status(setup, mode PK, enabled, paused_reason, rolling_n, rolling_expectancy_r)

signals(id bigserial PK, symbol, side text, setup text, mode text,
        score int, grade text,
        entry_low, entry_high, entry_price, sl, tp1, tp2, tp3, invalidation_level numeric,
        risk_pct numeric, state text, reasons jsonb,
        created_at, expires_at, filled_at, closed_at timestamptz,
        result_r numeric, telegram_message_id bigint)

signal_events(id bigserial PK, signal_id FK, type text, severity text,
              payload jsonb, created_at timestamptz, telegram_message_id bigint)

news_events(id bigserial PK, source text, kind text,   -- scheduled | breaking
            title text, scheduled_at timestamptz,
            actual text, forecast text, previous text,
            impact text, symbols text[], created_at timestamptz)

settings(key text PK, value jsonb)
```

---

## 13. Cấu hình mặc định

```yaml
mode: balanced                 # balanced | high_winrate
universe:
  top_n_by_volume: 80
  min_volume_24h_usd: 20_000_000
  max_spread_pct: 0.05
  quote: USDT
timeframes: {htf_filter: 1d, trend: 4h, setup: 1h, trigger: 15m}
indicators:
  ema: [34, 89, 200]
  rsi: 14
  macd: [12, 26, 9]
  adx: 14
  atr: 14
  bb: {length: 20, std: 2.0}
  volume_sma: 20
  volume_zscore_window: 20
  swing_fractal: 3             # swing chỉ được xác nhận sau 3 nến bên phải
  fib_zone: [0.5, 0.618]
filters:
  adx_min: {balanced: 20, high_winrate: 25}
  btc_max_against_1h_pct: 2.0
  news_blackout_min: 30
  min_rr_tp2: {balanced: 2.0, high_winrate: 1.5}
  max_sl_atr: 3.0
  cooldown_hours: 4
  max_cost_r: null              # loại lệnh có chi phí khứ hồi ước tính > N R (null = tắt)
scoring:
  min_score: {balanced: 70, high_winrate: 80, chase: 75}
  grade_a_min: 80
  points: {...}                 # điểm con, xem bảng §5.2; phái sinh = 15 → backtest quy về thang 100
strategies:
  trend_pullback:
    pullback_lookback_1h: 3
    rsi_pullback: [40, 50]      # SHORT: [50, 60]
    rsi_block: 75               # SHORT: 25
    ema_slope_lookback_4h: 5
    strength_lookback_15m: 96   # 24h
risk:
  risk_pct: 1.0
  chase_risk_pct: 0.5
entry:
  zone_atr: 0.2
  expiry_1h_candles: 4
sl:
  buffer_atr: {balanced: 0.3, high_winrate: 0.5}
  min_atr: {balanced: 0.0, high_winrate: 2.0}   # SL tối thiểu theo ATR(1H)
tp:
  balanced: {tp1_r: 1.0, tp1_close: 0.4, tp2_r: 2.0, tp2_close: 0.3, tp3_r: 3.0}
  high_winrate: {tp1_r: 0.7, tp1_close: 0.5, tp2_r: 1.5}
  trailing: {ema: 34, timeframe: 1h, chandelier_atr: 3.0}
chase:
  enabled: true                # tự tắt ở high_winrate
  validity_min: 5
  price_band_atr_15m: 0.3
  max_sl_atr_1h: 1.5
  volume_mult: 2.0
  max_dist_ema34_atr_15m: 2.0
  rsi_max_long: 80
  rsi_min_short: 20
  funding_max_pct: 0.05
  btc_max_move_1h_pct: 1.0     # BTC đi ngược lệnh tối đa trong 1h
anomaly:
  shock_candle_atr_15m: 2.0
  shock_candle_immediate_atr_15m: 3.0
  volume_zscore: 3.0
  btc_move_15m_pct: 1.5
  oi_drop_1h_pct: 5.0
  funding_extreme_pct: 0.05
  spread_mult: 3.0
  dedup_window_min: 30
  cut_reminder_min: 5
news:
  daily_digest_local: "07:00"
  pre_alert_min: 60
  pre_action_min: 15
  btc_reaction_pct: 1.0
  btc_reaction_window_min: 5
stats:
  rolling_window: 30            # tự tạm dừng setup nếu expectancy < 0
costs:                          # dùng cho backtest và tính result_r khi chạy thật
  taker_pct: 0.05               # Binance USD-M VIP0
  maker_pct: 0.02
  slippage_pct: [0.05, 0.1]     # mỗi chiều
timezone_display: Asia/Ho_Chi_Minh
```

---

## 14. Backtest và đo lường

1. Ít nhất 1–2 năm OHLCV, gồm giai đoạn tăng, giảm và đi ngang.
2. Tính phí theo biểu phí sàn (Binance VIP0: taker 0.05%, maker 0.02%), funding khi giữ lệnh, trượt giá 0.05–0.1% mỗi chiều.
3. Không look-ahead; chỉ nến đã đóng.
4. TP và SL cùng có thể chạm trong một nến → SL trước.
5. Walk-forward: tối ưu trên 70% đầu, kiểm tra trên 30% sau, không chỉnh thêm.
6. Kiểm tra độ bền: đổi EMA89 thành EMA80/EMA100 mà kết quả sụp đổ thì đang overfit; giữ ít tham số tối ưu.
7. Paper trading 4–8 tuần với dữ liệu thật.

Quy ước mô phỏng (code: `backtest/simulator.py`):
- LONG đặt mua giới hạn ở cận trên vùng entry: khớp khi low ≤ entry_high, giá khớp = min(open, entry_high). Nến khớp chỉ xét SL.
- Mỗi nến xét SL trước, rồi TP1 → TP2 → TP3; SL dời hoà vốn có hiệu lực từ nến sau. Sau TP2 phần còn lại thoát khi nến 1H đóng qua EMA nhanh 1H.
- Cắt lệnh khi phá cấu trúc (trước TP2): nến 15m đóng dưới đáy swing 15m gần nhất hình thành sau khi khớp (fractal đã xác nhận) và dưới EMA nhanh 1H; hoặc nến 1H đóng dưới EMA giữa 1H / dưới swing tạo setup. Chưa mô phỏng luật BTC phá đáy và tin vĩ mô.
- Chi phí: phí taker 0.05% cho mọi lần khớp, trượt giá bất lợi mỗi chiều, funding giả định 0.01%/8h (không có lịch sử funding).
- high_winrate: TP2 chốt 30% (SPEC không ghi; tỉ lệ 50/30/20), phần còn lại trailing.

| Chỉ số | Mức tham khảo |
| --- | --- |
| Expectancy sau phí | > +0.2R |
| Profit factor | > 1.3 |
| Max drawdown | < 15–20% khi rủi ro 1%/lệnh |
| Số tín hiệu | ≥ 100 |
| Winrate, tỉ lệ chạm TP1, chuỗi thua dài nhất | Báo cáo kèm, đọc cùng R:R |

Tách kết quả theo setup, chế độ, LONG/SHORT, hạng A/B, nhóm coin, trạng thái thị trường. Khi chạy thật, expectancy trượt 30 tín hiệu của một setup < 0 → tự tạm dừng setup và báo.

---

## 15. Lộ trình

| Giai đoạn | Nội dung | Cổng để qua |
| --- | --- | --- |
| 1. Dữ liệu + backtest (2–3 tuần) | Thu thập nến, module chỉ báo, setup Trend pullback, backtest có chi phí, walk-forward | Expectancy sau phí ≥ +0.2R trên phần dữ liệu kiểm tra |
| 2. Bot Telegram + paper trading (1–2 tuần code, 4–8 tuần chạy) | Scanner realtime, chấm điểm, chart, state machine, Docker trên VPS, tự ghi kết quả | ≥ 100 tín hiệu, profit factor > 1.3, sát backtest — **trước khi dùng tiền thật** |
| 3. Cắt lệnh khẩn, tin vĩ mô, thống kê (2–3 tuần) | Mục 8, 9, 10, /stats, tự tạm dừng setup | Chạy ổn định, không bỏ sót nến, không mất kết nối kéo dài |
| 4. Mở rộng (tuỳ chọn) | Breakout-retest, Squeeze, lệnh đuổi đầy đủ, dashboard web, auto-trade với key không quyền rút | — |

---

## 16. Rủi ro

- Thị trường đổi trạng thái làm setup hết hiệu quả → cơ chế tự tạm dừng theo expectancy trượt.
- Overfit khi tối ưu nhiều tham số.
- Kỹ thuật: mất WebSocket, thiếu nến → reconnect, bù nến, heartbeat, báo lỗi qua Telegram.
- Sàn: bảo trì, delist, râu nến, mark price khác last price → khi chạy thật, TP/SL/thanh lý kích hoạt theo mark price; backtest dùng OHLC last price (dữ liệu lịch sử chỉ có loại này).
- Đây là gợi ý kỹ thuật, không phải lời khuyên đầu tư; mọi ngưỡng phải kiểm chứng bằng backtest.
