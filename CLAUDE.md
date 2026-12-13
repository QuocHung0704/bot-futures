# TrendGuard — bot Telegram tín hiệu futures

Tên dự án: **BotFuturesTrend** (package Python: `app/`). Thư mục gốc: `bot-telegram/`.

Bot Telegram dùng cá nhân: quét các cặp futures USDT-M trên Binance/Bybit, gửi tín hiệu LONG/SHORT có ảnh chart, entry, SL, TP; báo huỷ/cắt lệnh ngay khi phá cấu trúc; cảnh báo bất thường và tin vĩ mô. Bot **chỉ thông báo**, không tự đặt lệnh (auto-trade là giai đoạn 4, tuỳ chọn).

Đặc tả đầy đủ (luật giao dịch, ngưỡng, state machine, mẫu tin nhắn, schema): @docs/SPEC.md

Người dùng (Hung) giao tiếp bằng tiếng Việt: trả lời, comment giải thích và nội dung tin nhắn Telegram bằng tiếng Việt; tên biến, hàm, module bằng tiếng Anh.

## Tech stack

- Python 3.12, asyncio, toàn bộ chạy trong một tiến trình (modular monolith)
- Dữ liệu sàn: ccxt (REST + WebSocket); dữ liệu public, chưa cần API key
- pandas, numpy; chỉ báo: TA-Lib (ưu tiên) hoặc pandas-ta / ta
- Backtest: vectorbt hoặc backtesting.py
- Telegram: aiogram 3, long polling
- Chart: mplfinance (PNG)
- PostgreSQL (+ TimescaleDB cho nến), SQLAlchemy 2 + Alembic; Redis cho state realtime và cooldown
- APScheduler, pydantic-settings + .env, loguru, pytest, ruff
- Docker + docker compose (app, postgres, redis); deploy VPS Singapore/Tokyo

## Cấu trúc thư mục

```
app/
  config.py        # pydantic-settings, mọi tham số ở đây
  data/            # collector: WebSocket nến, REST OI/funding, bù nến thiếu
  indicators/      # hàm thuần tính chỉ báo
  strategies/      # mỗi setup một file; DÙNG CHUNG cho backtest và live
  scoring/         # bộ lọc bắt buộc + chấm điểm
  signals/         # state machine vòng đời tín hiệu
  anomaly/         # detector bất thường + phá cấu trúc
  news/            # lịch vĩ mô, tin nóng
  charts/          # vẽ PNG
  bot/             # handlers Telegram, formatter tin nhắn, hàng đợi ưu tiên
  storage/         # models, repositories
backtest/
tests/
docker-compose.yml
.env.example
```

## Quy tắc bắt buộc (invariants)

1. **Chỉ tính trên nến đã đóng.** Ngoại lệ duy nhất: detector nến sốc > 3 ATR(15m) chạy trong nến đang chạy.
2. **Không look-ahead.** Khi ghép khung lớn vào khung nhỏ, chỉ dùng nến khung lớn đã đóng trước thời điểm tín hiệu.
3. **Strategy là hàm thuần** trong `app/strategies/`: nhận DataFrame + config, trả về signal hoặc None, không I/O. Backtest và live gọi cùng một hàm.
4. **Không hard-code tham số.** EMA 34/89/200, ngưỡng, bội số ATR, chế độ `balanced` / `high_winrate` đều nằm trong `config.py` (giá trị mặc định ở SPEC mục Cấu hình).
5. **Lưu trước, gửi sau.** Tín hiệu và mọi sự kiện được ghi DB trước khi gửi Telegram.
6. **Tin khẩn cấp** ([CẮT LỆNH NGAY], [HỦY LỆNH]) đi hàng đợi ưu tiên cao nhất, bỏ qua cooldown, anti-spam và gộp tin.
7. **Thống kê trung thực.** Lệnh bị cắt/huỷ vẫn được ghi kết quả R và tính vào /stats.
8. **Backtest có chi phí:** phí taker/maker, funding, trượt giá; nếu TP và SL cùng có thể chạm trong một nến thì giả định SL chạm trước.
9. **Bảo mật:** bot chỉ phản hồi `TELEGRAM_ALLOWED_CHAT_ID`; không commit `.env`; API key (nếu có sau này) không có quyền rút.
10. **Thời gian:** lưu UTC, hiển thị giờ Asia/Ho_Chi_Minh.

## Lệnh thường dùng

Quản lý dependency bằng **uv** (`pyproject.toml` + `uv.lock`). Trên máy này uv cài qua pip nên gọi bằng `python -m uv`.

```bash
uv sync                              # tạo .venv, cài deps (+ group dev)
docker compose up -d postgres redis  # hạ tầng cho chạy local
uv run alembic upgrade head          # schema DB (migrations/versions/)
uv run python -m app                 # chạy scheduler (OI/funding 5 phút, universe + nến hằng ngày)
docker compose up -d --build         # bot chạy trong container app (tự migration); KHÔNG chạy song song với `python -m app` local
docker compose logs -f app
uv run python -m app.data universe   # cập nhật bảng symbols (top N live)
uv run python -m app.data history    # tải lịch sử đầy đủ cho backtest (chạy lại được)
uv run python -m app.data history --symbols BTCUSDT --tf 1h   # chỉ tải cặp/khung chỉ định
uv run python -m app.data sync       # bù nến mới nhất bằng REST
uv run python -m app.data gaps --fix # báo cáo và bù nến thiếu
uv run python -m app.data derivatives
uv run pytest -q                     # test marker `db` cần postgres đang chạy (tự skip nếu không)
uv run ruff check . && uv run ruff format .
uv run python -m backtest.run --setup trend_pullback --mode balanced   # universe point-in-time
uv run python -m backtest.run --symbols BTCUSDT,ETHUSDT --ema 34,100,200 --slippage 0.1
uv run python -m backtest.run --set sl.min_atr.balanced=1.5 --label minsl1.5   # ghi đè tham số bất kỳ
```

Schema DB: models ở `app/storage/models.py`, enum ở `app/storage/enums.py`; migration viết tay (giá trị enum chép cứng trong migration). Khi đổi model phải thêm migration mới và kiểm tra bằng `uv run alembic check`. Hypertable tạo với `create_default_indexes => FALSE` (khoá chính ghép đã đủ, và để `alembic check` không báo lệch).

Postgres trong compose map ra **cổng 5433** trên máy (5432 đã có PostgreSQL cài sẵn); Redis cổng 6379. Dùng `127.0.0.1` thay vì `localhost` (Windows thử IPv6 trước, mỗi kết nối chậm ~2s).

Live (`python -m app`): `app/live/runner.py` ghép WebSocket (`app/data/stream.py`) → `MarketState` (`app/live/market.py`) → Position Monitor + Signal Engine (`app/signals/`). Vòng đời lệnh: `app/signals/lifecycle.py` dùng chung với `backtest/simulator.py` — sửa luật vào/ra lệnh ở đó để live và backtest luôn khớp.

Ghi nến dùng COPY qua kết nối asyncpg gốc (`repositories._asyncpg_conn`); phải chạy một lệnh SQLAlchemy trước để mở transaction, nếu không COPY chạy autocommit.

(Cập nhật mục này khi lệnh thực tế thay đổi.)

## Cách làm việc

- Làm theo lộ trình trong SPEC; giai đoạn sau chỉ bắt đầu khi giai đoạn trước qua cổng số liệu.
- Danh sách việc: @docs/TASKS.md — tick `[x]` khi xong việc.
- Mỗi lượt backtest có kết luận thì ghi vào `docs/BACKTEST_LOG.md` (cấu hình, bảng kết quả, kết luận).
- Viết test cho: hàm chỉ báo (so với giá trị tham chiếu), bộ lọc và chấm điểm, mọi chuyển trạng thái của state machine, các detector phá cấu trúc.
- Có type hints đầy đủ; ưu tiên hàm nhỏ, thuần.
- Khi thay đổi luật giao dịch hay ngưỡng, cập nhật `docs/SPEC.md` trong cùng thay đổi.

## Trạng thái hiện tại

Giai đoạn 0 xong: khung `app/` (module nghiệp vụ mới có `__init__.py`), `config.py` đủ tham số SPEC §13 (đã chốt sàn Binance USD-M, ATR(1H), spread, phí), migration `0001` đã chạy và kiểm chứng trên TimescaleDB, Docker image chạy được.

Giai đoạn 1 đang làm: nhánh dữ liệu xong (`app/data/`: tải lịch sử data.binance.vision, universe point-in-time, bù nến, thu OI/funding định kỳ qua scheduler). Nhánh chỉ báo xong (`app/indicators/`: core, structure, mtf, `add_indicators`). Setup Trend pullback xong (`app/strategies/trend_pullback.py`: `build_context` + `evaluate`, `app/scoring/`). Engine backtest xong (`backtest/`: simulator, metrics, engine, run). Tiếp theo: chạy backtest đầy đủ và cải thiện setup tới khi qua cổng (out-of-sample expectancy ≥ +0.2R).
