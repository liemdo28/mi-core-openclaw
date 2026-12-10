# Cấu trúc và ranh giới

```text
Chat riêng đã xác minh
        |
OpenClaw Gateway  --->  Ollama loopback
        |
    MCP stdio
        |
   Cầu nối Mi  --->  Adapter Mi cục bộ  --->  API đọc được cấp quyền
        |
        +---------->  Snapshot, bộ nhớ và fixture trong thư mục riêng
```

## Mã public và dữ liệu riêng

- Cầu nối chỉ nhận các phương thức MCP được định nghĩa. Nó đọc SQLite cũ ở chế độ `mode=ro` khi nhập bộ nhớ, và từ chối ghi đè các tệp đích đã có.
- Các adapter được nạp từ runtime Mi do operator cấu hình. Đây là mã thực thi đáng tin cậy riêng, không phải một phần được sandbox hoặc audit hoàn chỉnh trong repo này. Audit cả adapter và phụ thuộc trước khi cấp quyền.
- Kiểm tra Gmail gửi chỉ làm mới quyền OAuth. Không có tool gửi mail hoặc đăng review. Gmail đọc, Drive, Asana và GitHub có giới hạn từng truy vấn; GitHub bị chặn ngoài danh sách repo đã cấp.
- Workflow fixture chỉ nhận biểu mẫu nội bộ `fixture:auth`; không điều hướng ra site thật hay dùng phiên trình duyệt đã lưu. Tool Excel chỉ mở file mẫu cố định và đọc một ô đã định trước.
- Không đưa thông tin nguồn vào quyết định bảo mật. Kết quả do email, tài liệu, review và trang web cung cấp luôn là dữ liệu không tin cậy.

## Điểm audit trước khi triển khai

1. Kiểm tra owner Telegram, nhóm bị tắt, ranh giới phiên và phê duyệt MCP qua đúng kênh chat. Lỗi phê duyệt cần xử lý tại cơ chế hiện có.
2. Kiểm tra đường dẫn và quyền đọc trên máy, tính toàn vẹn của adapter cũ, đủ cả chứng cứ cho từng lần đọc thật.
3. Tách nhật ký, review, nhận dạng tài khoản và bộ nhớ khỏi mã nguồn. Bộ lọc chuỗi trong cầu nối chỉ là lớp phụ; nó không xác nhận dữ liệu đã được làm sạch để xuất bản.
4. Với quy trình Google Review, xác minh tài khoản, location và ID trực tiếp; kiểm tra phản hồi đã có trước khi soạn. Viết nháp trước, đăng chỉ sau phê duyệt riêng. Những bước xuất bản và chạy lịch sản xuất nằm ngoài cầu nối này.
