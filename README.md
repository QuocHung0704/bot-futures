# BotFuturesTrend

Bot Telegram gửi tín hiệu LONG/SHORT cho futures USDT-M trên Binance: quét top cặp theo volume, gửi entry/SL/TP kèm ảnh chart, theo dõi lệnh và báo khớp/TP/SL/cắt lệnh. Bot **chỉ thông báo**, không tự đặt lệnh. Hiện chạy ở chế độ **paper** (tin có nhãn 🧪 THỬ NGHIỆM) cho tới khi strategy qua cổng backtest.

Đặc tả: [docs/SPEC.md](docs/SPEC.md) · Việc cần làm: [docs/TASKS.md](docs/TASKS.md) · Nhật ký backtest: [docs/BACKTEST_LOG.md](docs/BACKTEST_LOG.md)

## Thành phần

| Thành phần | Vai trò |
| --- | --- |
| `app/data/stream.py` | WebSocket Binance: nến 15m + mark price, tự kết nối lại |
| `app/live/` | Nến trong RAM (gộp 1h/4h/1d), ghép các thành phần, watchdog |
| `app/strategies/`, `app/scoring/` | Setup Trend pullback, bộ lọc, chấm điểm (dùng chung backtest) |
| `app/signals/` | Signal Engine, Position Monitor (paper), vòng đời lệnh, lưu DB |
| `app/bot/` | Lệnh Telegram, định dạng tin, hàng đợi gửi có ưu tiên |
| `app/charts/` | Ảnh chart PNG |
| `backtest/` | Backtest, phân tích chất lượng điểm vào |
| PostgreSQL + TimescaleDB | Nến, tín hiệu, sự kiện, cài đặt |

## Cấu hình

```bash
cp .env.example .env
```

Điền tối thiểu:

```env
TELEGRAM_BOT_TOKEN=...          # từ @BotFather
TELEGRAM_ALLOWED_CHAT_ID=...    # bot chỉ trả lời chat này
```

Mọi tham số giao dịch nằm ở `app/config.py`; ghi đè bằng biến môi trường, tham số lồng nhau dùng `__` (vd `RISK__RISK_PCT=0.5`). Một số cài đặt đổi được ngay trên Telegram bằng `/settings`.

## Chạy bằng Docker (khuyến nghị)

```bash
docker compose up -d --build          # postgres + redis + bot; tự chạy migration khi khởi động
docker compose logs -f app            # xem log
docker compose ps                     # cột STATUS có (healthy) khi bot chạy bình thường
docker compose restart app            # khởi động lại (lệnh đang mở được nạp lại từ DB)
```

Lần đầu chạy trên máy mới, DB trống: bot tự lấy universe và tải nến khởi đầu qua REST (vài phút). Lịch sử đầy đủ cho backtest tải riêng:

```bash
docker compose exec app python -m app.data history     # ~2 năm, vài giờ, chạy lại được
```

## Chạy local (phát triển)

Cần Python 3.12 và [uv](https://docs.astral.sh/uv/).

```bash
uv sync
docker compose up -d postgres redis   # Postgres ở cổng 5433, Redis 6379
uv run alembic upgrade head
uv run python -m app                  # bot (đừng chạy cùng lúc với container app)
uv run pytest -q
```

## Deploy lên VPS

1. VPS Linux ở Singapore hoặc Tokyo (gần máy chủ Binance), tối thiểu 2 vCPU / 4 GB RAM / 40 GB SSD (DB lịch sử ~6 GB).
2. Kiểm tra VPS truy cập được Binance futures:
   ```bash
   curl -s https://fapi.binance.com/fapi/v1/time
   ```
   Có JSON `serverTime` là được. Bị chặn (HTTP 451/403) thì chọn vùng khác.
3. Cài Docker + Docker Compose, rồi:
   ```bash
   git clone https://github.com/QuocHung0704/bot-futures.git && cd bot-futures
   cp .env.example .env && nano .env      # điền token, chat id
   docker compose up -d --build
   ```
4. Kiểm tra: `docker compose ps` (app `healthy`), nhắn `/status` cho bot.
5. Cập nhật phiên bản mới: `git pull && docker compose up -d --build app`.
6. Sao lưu DB định kỳ (vd cron hằng ngày):
   ```bash
   docker compose exec -T postgres pg_dump -U trendguard -Fc trendguard > backup_$(date +%F).dump
   ```

Không chạy hai bản bot cùng lúc với cùng một DB (sẽ gửi tín hiệu trùng).

## Lệnh Telegram

| Lệnh | Chức năng |
| --- | --- |
| `/status` | WebSocket, số cặp đang quét, nến mới nhất, chế độ |
| `/active` | Lệnh đang mở và R hiện tại |
| `/stats [7d\|30d]` | Winrate, tỉ lệ chạm TP1, expectancy, PF |
| `/chart BTCUSDT 1h` | Ảnh chart (15m, 1h, 4h, 1d) |
| `/signal 12` | Lịch sử một tín hiệu |
| `/pause`, `/resume` | Tạm dừng / bật lại gửi tín hiệu mới |
| `/settings` | Xem/đổi chế độ, % rủi ro, điểm tối thiểu, coin loại trừ |

Bot tự gửi: tín hiệu mới (ảnh + chi tiết), cập nhật lệnh (reply vào tin gốc), cảnh báo hệ thống (mất WebSocket > 2 phút, không có nến mới > 20 phút, job lỗi) và báo cáo ngày lúc 07:00 giờ Việt Nam.

## Backtest

```bash
uv run python -m backtest.run --mode balanced                      # toàn universe point-in-time
uv run python -m backtest.run --symbols BTCUSDT,ETHUSDT --set sl.min_atr.balanced=1.5
uv run python -m backtest.entry_quality                            # winrate +1R theo từng đặc trưng
```

⚠️ Đây là công cụ gợi ý kỹ thuật, không phải lời khuyên đầu tư.
