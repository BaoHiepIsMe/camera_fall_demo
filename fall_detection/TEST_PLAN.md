# Test thời gian thực (camera cao 2–2,5 m, góc phòng, nhìn chéo xuống, thấy sàn)

**An toàn:** chỉ ngã giả lên nệm dày, luôn có người đứng cạnh.

## Chạy

```powershell
# Độc lập (cửa sổ OpenCV, bấm q để thoát), có log từng frame
python -m fall_detection.run --source 0 --debug-log debug.csv
# Hoặc qua server cho app Flutter (mặc định dùng GRU; --detector legacy = heuristic cũ)
cd server; python server.py --source 0 --debug-log debug.csv
```

Lúc khởi động phải in: `Cửa sổ 30 frame @ 15 fps | ngưỡng kích hoạt 0.977 | xác nhận 1.0s | low_ratio 0.6 | missing_start False`
(đúng với `models/fall_gru.json`). Báo ngã: console + ảnh `alerts/fall_*.jpg` + dòng trong `alerts/events.csv`.
Ghi giờ trên đồng hồ khi bắt đầu ngã, rồi so với cột `time` trong `events.csv` để biết báo sau bao lâu.

## Bảng kết quả (mỗi tình huống 3 lần)

| # | Tình huống | Mong đợi | Lần 1 | Lần 2 | Lần 3 | Ghi chú (thời gian báo, lỗi) |
|---|-----------|----------|-------|-------|-------|------------------------------|
| 1 | Đứng, đi lại 1 phút | Không báo | | | | |
| 2 | Ngồi phịch xuống ghế | Không báo | | | | |
| 3 | Nằm xuống giường / sofa từ từ | Không báo | | | | |
| 4 | Cúi nhặt đồ dưới đất | Không báo | | | | |
| 5 | Ngã (giả) lên nệm rồi nằm yên 3 giây | **Phải báo** | | | | sau ... giây |
| 6 | Ngã rồi đứng dậy ngay | Ghi lại có báo hay không | | | | |
| 7 | Ngã chỗ bị bàn / ghế che một phần | Ghi lại có báo hay không | | | | |
| 8 | Đi ra khỏi khung hình | Không báo | | | | |

Điền mỗi ô: `OK` / `BÁO SAI` / `BỎ SÓT` (với 6, 7: `BÁO` / `KHÔNG BÁO`).
