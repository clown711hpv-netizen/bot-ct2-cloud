# bot-ct2-cloud — CT-2.0 GIẢ LẬP trên GitHub Actions (dữ liệu OKX USDT-SWAP)

⛔ Không giao dịch thật, không API key — chỉ đọc API công khai OKX.

- `ct2_cloud.py`: một lượt chạy dài (≤ 5h45m): kiểm giá ~20 s/lần bằng nến 1m OKX (H/L), vào lệnh khi nến 4H đóng,
  trailing dời sau mỗi nến 4H, khớp stop = stop×(1∓0,3%) (gap → giá mở 1m ×(1∓0,3%)), funding OKX thật.
  Khởi động mỗi lượt xét bù khoảng trống bằng nến 1m. Commit state mỗi ~12 phút và khi kết thúc.
- `ct2_cloud_test.py`: self-test (API giả).
- Sổ: `state_ct2.json`, `trades_live_ct2.csv` (tên coin dạng Binance, nối tiếp bot local), `log_ct2_cloud.txt` (giờ UTC).
- Workflow `.github/workflows/ct2.yml`: cron `*/30` (dự phòng) + mỗi lượt tự hẹn lượt kế (`gh workflow run`), concurrency `ct2-bot` (không chạy chồng; lượt mới xếp hàng).
  Telegram khi vào/ra lệnh qua secrets `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- GitHub tắt lịch sau 60 ngày repo không hoạt động; bot commit state đều nên không bị tắt (nếu bị tắt: bật lại ở tab Actions).

Quay về chạy local: tắt workflow (`gh workflow disable ct2.yml`), chép `state_ct2.json` + `trades_live_ct2.csv` về
`Desktop\Future\bot-ct2\`, bật lại task `BotCT2-GiuChay`.
