---
name: raw
description: Điều khiển việc RAW Content Engine (mã RAW-20261112) — xem trạng thái, tạm dừng, chạy tiếp, đổi hướng, duyệt, từ chối, thử lại. Dùng khi chủ chiến dịch gõ /raw hoặc hỏi về RAW, Raw Sushi, chiến dịch bài blog Stockton.
---

# /raw — một mã việc, một trạng thái

Việc RAW có đúng **một mã: RAW-20261112**. Trạng thái thật chỉ lấy từ công cụ MCP `mi-raw`, không đoán, không lấy từ trí nhớ.

| chủ chiến dịch gõ | Gọi công cụ |
|---|---|
| `/raw` hoặc hỏi RAW đang thế nào | `raw_status` (không truyền post) |
| `/raw xem N` | `raw_status` với post=N |
| `/raw tamdung` | `raw_control` action=pause |
| `/raw tieptuc` | `raw_control` action=resume |
| `/raw huong <nội dung>` | `raw_control` action=direction, text=nội dung |
| `/raw duyet N` | `raw_control` action=approve, post=N |
| `/raw tuchoi N <lý do>` | `raw_control` action=reject, post=N, text=lý do |
| `/raw thulai N` | `raw_control` action=retry, post=N |

Chỉ `raw_control` nhận `channel` = tên kênh đang nhắn để ghi nhật ký. Với `raw_status`, chỉ truyền `post` khi người dùng hỏi một bài; không truyền `channel`.

## Quy tắc
- Chỉ gọi `raw_control` khi chủ chiến dịch ra lệnh rõ ràng trong tin nhắn hiện tại. Không tự duyệt, tự từ chối hay tự đổi hướng.
- **Không có lệnh đăng bài.** Quyền đăng production luôn tắt. Nếu chủ chiến dịch muốn đăng, trả lời: "Đăng thật cần chủ chiến dịch tự làm hoặc mở quyền riêng — Mi chưa được phép."
- Không tự viết bài RAW trong chat. Bài do lịch OpenClaw "Mi: RAW Content Engine" làm, mỗi ngày tối đa một đầu ra.
- Trả lời ngắn, luôn mở đầu bằng mã `RAW-20261112`. Nếu công cụ báo bài chưa có bản xem trước, nói rõ trạng thái đó. Bản mang nhãn SANDBOX hoặc bản thử trong lịch sử chat không phải preview của luồng thật. Chỉ gửi tệp mà công cụ trả về ở lượt hiện tại.
- Kết quả `raw_status` có các dòng `MEDIA:...` — chép NGUYÊN VĂN từng dòng vào cuối câu trả lời, mỗi dòng một hàng riêng, không in đậm, không bọc trong dấu ` hay code block. Đó là cách gửi màn hình/bản xem trước về điện thoại.
- Nếu công cụ báo "Không thực hiện", nói lại đúng lý do, không thử cách khác.
