# Kiểm thử RAW Content Engine trên OpenClaw

Audit trên máy tính ngày 11/12/2026. Sandbox dùng một cơ sở dữ liệu riêng cho công việc `RAW-20261112`.

| Bước | Kết quả |
| --- | --- |
| Tạm dừng qua Telegram Web | Lượt lập lịch thử bỏ qua. |
| Tiếp tục và từ chối bài 4 bản 2 qua Zalo Desktop | Cùng mã việc. Sandbox làm lại đúng bài 4 và tạo duy nhất bản 3. Hai lượt chạy lặp đều bỏ qua. |
| Duyệt bài 4 bản 3 qua Telegram Web | Bản 3 đạt QA 9/9 và chuyển sang đã duyệt. |
| Đọc lại qua Zalo Desktop | Cùng mã việc, bài 4 bản 3 đã duyệt, bài 5 chờ đến 09:00 ngày 14/12/2026 (giờ Việt Nam). |
| Kiểm tra mốc đến hạn trên bản sao sandbox | Lúc 08:59:59, bộ lập lịch trả “Chưa đến hạn”. Bộ tạo nội dung không được gọi và bài 5 vẫn ở phiên bản 0. |

Audit dùng cầu nối chat tạm thời trỏ cứng vào sandbox. Cầu nối được gỡ sau kiểm tra. Đồng hồ mô phỏng dùng cho kiểm tra lịch. Không có lượt chạy bài thật hay xuất bản.

## Cấu hình cục bộ

`src/raw_job.py` là bộ điều khiển chuẩn bị bản nháp và quản lý lịch, QA, trạng thái duyệt. `skills/raw/SKILL.md` mô tả cách gọi MCP. Quyền xuất bản được khóa ở tầng dữ liệu.

Đặt `RAW_STATE` và `RAW_EXPORT` vào thư mục riêng của môi trường thử. Nếu cần nhập lịch sử, đặt `MI_LEGACY_ROOT` vào thư mục Jarvis được phép đọc. Chỉ đặt `RAW_NOTIFY` khi người phụ trách đã chọn đích nhận thông báo. Giá trị mặc định để trống. Để xử lý ảnh xem trước, cài Pillow cho Python chạy bộ điều khiển. Các bước dùng nhà cung cấp thật cần một Gateway OpenClaw đã cấu hình tuyến viết và tạo ảnh.

Có thể kiểm tra danh mục MCP mà không khởi tạo trạng thái hoặc gọi nhà cung cấp.

```powershell
'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python -B src/raw_job.py mcp
```
