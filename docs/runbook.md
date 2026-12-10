# Runbook cục bộ

## Chuẩn bị

Giữ OpenClaw và Ollama đang hoạt động. Không dùng repo công khai làm workspace thật. Tạo thư mục riêng ngoài checkout cho runtime Mi, snapshot riêng và workspace OpenClaw đang dùng. Đặt ba biến môi trường trước khi khởi động cầu nối:

| Biến | Mục đích |
| --- | --- |
| `MI_LEGACY_ROOT` | Runtime Mi cũ đã kiểm tra, có thư mục `scripts` và dữ liệu riêng tương thích |
| `MI_PRIVATE_STATE` | Thư mục riêng cho `workflow-recipes.json` |
| `MI_OPENCLAW_WORKSPACE` | Workspace riêng chứa `operations/test/sample.xlsx` khi cần test Excel |

Trong cấu hình MCP cục bộ, đặt chương trình là Python và truyền đường dẫn tuyệt đối đến `src/bridge.py`. Chuyển ba biến môi trường trên vào tiến trình MCP qua cấu hình riêng. Giữ chế độ phê duyệt của operator và chỉ cho chat riêng đã xác minh sử dụng. `python src/bridge.py describe` liệt kê hợp đồng tool để rà offline. Tham khảo [MCP CLI của OpenClaw](https://docs.openclaw.ai/cli/mcp) để đăng ký và probe đúng phiên bản.

Python của cầu nối cần các phụ thuộc do adapter Mi cũ yêu cầu. `requirements-fixture.txt` chỉ dành cho Excel mẫu. Tạo fixture tổng hợp dành cho test với sheet `Chi phi`, cột A/B chứa tên hạng mục và số tiền, ô `A2` là `Van phong` và `B2` là số nguyên. So sánh phản hồi với dữ liệu của chính fixture đã dùng.

## Kiểm tra theo thứ tự

1. Kiểm tra offline trước. Xác nhận MCP trả danh mục tool dù chưa đặt đường dẫn riêng.
2. Kiểm tra file mẫu tại chỗ. `python src/bridge.py test-live-reads` là bước tùy chọn cho operator đã cấp quyền đọc: lệnh chạy các fixture trình duyệt và gọi API thật hoặc làm mới OAuth. Không dùng lệnh này trong CI công khai.
3. Nếu cần nhập bộ nhớ cũ, chạy `python src/bridge.py migrate <workspace-riêng>` sau khi sao lưu và xem lại quyền. Lệnh ghi snapshot mới làm việc cục bộ, không tự bật workflow. Với workspace đã có `MEMORY.md`, hợp nhất thủ công sau review thay vì ghi đè.
4. Kiểm tra nhận và trả tin trên kênh riêng, rồi dùng dữ liệu tổng hợp để thử tool có phê duyệt. Tách kết quả probe, đọc có quyền và nghiệm thu trọn luồng.
5. Kiểm tra Google Reviews qua kết nối Business Profile đang hoạt động; nếu refresh OAuth bị từ chối, để owner đăng nhập lại. Dừng ở bản nháp. Không chạy lại hoặc tự bật lịch cũ để kiểm tra.

Script `scripts/start-ollama.ps1` nhận tham số `-ModelsDirectory` và tùy chọn `-OllamaPath`, `-Port`, không đổi thiết lập toàn hệ thống hoặc tự đăng ký chạy cùng Windows. Đối chiếu phiên bản thực tế với [hướng dẫn cài OpenClaw](https://docs.openclaw.ai/install) và [thiết lập Telegram](https://docs.openclaw.ai/channels/telegram).
