# Danh sách việc — BotFuturesTrend

Theo lộ trình SPEC §15. Tick `[x]` khi xong; giai đoạn sau chỉ bắt đầu khi giai đoạn trước qua **cổng** số liệu.

---

## Giai đoạn 0 — Nền tảng

- [x] Khung package `app/`, `config.py` đủ tham số SPEC §13, Docker compose (app + TimescaleDB + Redis)
- [x] Schema DB: 8 bảng + migration `0001`; `candles`, `derivatives_snapshots` là hypertable
- [x] Chạy migration trên TimescaleDB thật; `alembic check` khớp; `downgrade base` → `upgrade head` chạy được
- [x] `docker compose build app` + chạy được image
- [x] Chốt ngưỡng còn mơ hồ: sàn Binance USD-M, "ATR" = ATR(1H), `max_spread_pct` 0.05%, BTC ngược ≤ 1%/1h cho lệnh đuổi, phí taker 0.05% / maker 0.02%, backtest bỏ điểm Phái sinh và quy về thang 100
- [x] Commit đầu tiên
- [x] Điền `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_ID` vào `.env` (tạo bot qua @BotFather)
- [x] Tạo remote (GitHub) và push

## Giai đoạn 1 — Dữ liệu + backtest Trend pullback (2–3 tuần)

**Dữ liệu** (`app/data/`, `app/storage/`)
- [x] Repository: upsert nến (`ON CONFLICT`), đọc nến theo symbol/tf/khoảng thời gian ra DataFrame
- [x] Cập nhật universe: top N USDT-M perpetual theo volume 24h qua ccxt → bảng `symbols`, đánh dấu delisted
- [x] Code tải lịch sử 15m/1h/4h/1d từ data.binance.vision + bù đuôi REST (`python -m app.data history`)
- [x] Universe point-in-time theo tháng (`universe_snapshots`) chống survivorship bias
- [ ] Chạy tải đầy đủ 2 năm (từ 2024-12-01) và kiểm tra gap
- [x] Kiểm tra timestamp liên tục, phát hiện và bù nến thiếu
- [x] Ghép đa khung không look-ahead (chỉ dùng nến khung lớn đã đóng) + test chống look-ahead
- [x] Bắt đầu thu OI/funding định kỳ ngay để tích luỹ dữ liệu phái sinh

**Chỉ báo** (`app/indicators/`) — hàm thuần, test so với giá trị tham chiếu
- [x] EMA, RSI, MACD histogram, ADX, ATR
- [x] Bollinger + BB width, volume SMA20, volume z-score
- [x] Swing high/low fractal (chỉ xác nhận sau N nến bên phải → tránh look-ahead)
- [x] Fibonacci 0.5–0.618, cấu trúc HH-HL, nến engulfing

**Setup + chấm điểm** (`app/strategies/`, `app/scoring/`)
- [x] Kiểu dữ liệu `SignalCandidate` — đầu ra chung của mọi strategy
- [x] `trend_pullback`: luật SPEC §4.1, LONG + SHORT đối xứng
- [x] Entry zone, SL (swing + buffer ATR, chặn min/max), TP1/TP2/TP3 theo mode, mức vô hiệu
- [x] Bộ lọc bắt buộc SPEC §5.1 (mỗi bộ lọc một hàm, trả về lý do bị loại)
- [x] Bảng điểm SPEC §5.2 + xếp hạng A/B; chế độ backtest bỏ Phái sinh, quy về thang 100
- [x] Khối lượng `qty = equity × risk_pct / |entry − SL|`

**Backtest** (`backtest/`)
- [x] Engine event-driven trên nến 15m, gọi đúng hàm trong `app/strategies/`
- [x] Mô phỏng vòng đời: hết hạn 4 nến 1H, chốt từng phần, SL hoà vốn, trailing EMA34 / Chandelier
- [x] Chi phí: phí taker/maker, funding, trượt giá 0.05–0.1%; TP và SL cùng nến → SL trước
- [x] Báo cáo: winrate, tỉ lệ chạm TP1, expectancy, profit factor, max drawdown, chuỗi thua; tách LONG/SHORT, hạng, nhóm coin
- [x] Code walk-forward 70/30 + tuỳ chọn `--ema` kiểm tra độ bền
- [ ] Chạy backtest đầy đủ trên universe point-in-time (2 mức trượt giá, EMA80/100)
- [x] CLI `python -m backtest.run --setup ... --mode ... --from ...`
- [ ] **Cổng:** expectancy sau phí ≥ +0.2R trên phần dữ liệu kiểm tra

## Giai đoạn 2 — Bot Telegram + paper trading (1–2 tuần code, 4–8 tuần chạy)

- [x] Collector realtime: WebSocket nến + mark price, sự kiện "nến đã đóng", reconnect, heartbeat
- [x] Scheduler: OI/funding định kỳ, universe hằng ngày, báo cáo ngày (07:00 giờ VN)
- [ ] Redis: chưa cần (cooldown/trùng lệnh tra Postgres; trạng thái lệnh dựng lại từ DB)
- [x] Signal Engine: nến đóng → chỉ báo → lọc → điểm → **lưu DB rồi mới gửi**
- [x] State machine (`app/signals/`): bảng chuyển hợp lệ, ghi `signal_events`, test mọi chuyển
- [x] Position Monitor: chạm entry/TP/SL theo mark price, hết hạn, tính `result_r` sau phí
- [x] Bot aiogram: chỉ phản hồi `TELEGRAM_ALLOWED_CHAT_ID`; /status /active /pause /resume /settings
- [x] Hàng đợi gửi có ưu tiên (~1 tin/giây), xử lý 429 `retry_after`, reply vào tin gốc
- [x] Formatter theo mẫu tin nhắn SPEC §11 (giờ VN)
- [x] Chart PNG (EMA, vùng entry, SL/TP, mức vô hiệu); /chart
- [x] Chạy bằng Docker (migration tự động, healthcheck heartbeat, xoay log); hướng dẫn VPS trong README
- [ ] Deploy lên VPS Singapore/Tokyo (thuê VPS, làm theo README)
- [ ] **Cổng:** ≥ 100 tín hiệu, profit factor > 1.3, sát backtest — trước khi dùng tiền thật

## Giai đoạn 3 — Cắt lệnh khẩn, cảnh báo, tin vĩ mô, thống kê (2–3 tuần)

- [ ] Detector phá cấu trúc SPEC §8 (chạy trước mọi việc khi nến đóng); BTC phá đáy → cắt mọi LONG altcoin
- [ ] Detector nến sốc > 3 ATR(15m) trong nến đang chạy
- [ ] Inline button **Đã cắt / Giữ lệnh**, nhắc lại sau 5 phút
- [ ] Cảnh báo bất thường SPEC §9 + anti-spam 30 phút, gộp tin
- [ ] Tin vĩ mô: digest 07:00, T−60, T−15, T, T+1→T+15, T+30 (SPEC §10.1)
- [ ] Tin nóng: RSS + thông báo sàn, lọc từ khoá, cắt lệnh khi coin dính hack/delist
- [ ] /stats [7d|30d] theo setup và chế độ
- [ ] Tự tạm dừng setup khi expectancy 30 lệnh < 0 (`setup_status`)
- [ ] **Cổng:** chạy ổn định, không bỏ sót nến, không mất kết nối kéo dài

## Giai đoạn 4 — Mở rộng (tuỳ chọn)

- [ ] Breakout-retest, Squeeze breakout (backtest riêng, qua cổng +0.2R)
- [ ] Lệnh đuổi đầy đủ (SPEC §4.4)
- [ ] Dashboard web
- [ ] Auto-trade với API key **không quyền rút**

---

## Quyết định còn mở

- [x] Cách cho điểm từng phần trong bảng §5.2 (đạt một phần điều kiện thì bao nhiêu điểm) — chốt ở GĐ1
- [ ] Nguồn lịch tin vĩ mô (lịch JSON miễn phí hay nhập tay hằng tuần); đo độ trễ "actual" — chốt ở GĐ3

## Đề xuất bổ sung (chưa làm, chọn khi cần)

**Schema**
- [ ] `signal_fills`: mỗi lần chốt một phần (%, giá, R, phí) để `result_r` đối soát được
- [ ] `backtest_runs` + `backtest_trades`: lưu kết quả backtest để so với paper trading
- [ ] TimescaleDB compression + retention policy cho `candles` (lưu ý: nén làm chậm ghi bù vào chunk cũ)
- [ ] Backfill OI 30 ngày gần nhất qua `/futures/data/openInterestHist` (5 phút)

**Kỹ thuật**
- [ ] Thiết kế Redis key (cooldown, nến mới nhất, anti-spam) ghi vào SPEC
- [ ] Thứ tự ưu tiên cấu hình: `.env` → bảng `settings` (đổi qua /settings), giới hạn key được đổi
- [ ] Test tích hợp với Postgres thật (repository, migration)

**Vận hành**
- [ ] CI GitHub Actions: ruff, pytest, `alembic check`
- [ ] pre-commit: ruff + chặn commit `.env`
- [x] Cảnh báo hệ thống qua Telegram: mất WebSocket > 2 phút, không có nến mới > 20 phút, job lỗi
- [ ] Sentry (`SENTRY_DSN`) + heartbeat ngoài (vd healthchecks.io) để biết khi CẢ bot chết
- [ ] Backup Postgres hằng ngày trên VPS
- [x] README: cài đặt, chạy local, deploy
- [x] Câu miễn trừ "gợi ý kỹ thuật, không phải lời khuyên đầu tư" trong /start (SPEC §16)
