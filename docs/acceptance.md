# Nghiệm thu Mi: từ cầu nối MCP đến trợ lý vận hành

## Quy tắc ghi kết quả

Một tiêu chí chỉ được ghi `PASS` khi có bằng chứng trên đúng bản mã và môi trường
được nêu. Dùng `FAIL`, `BLOCKED` và `NOT_TESTED` cho các trạng thái còn lại.
Không đổi `BLOCKED` thành `PASS` bằng cách bỏ tiêu chí khỏi báo cáo. Không dùng
test với adapter giả để chứng nhận tài khoản hoặc API thật.

Repo này chứa candidate, cầu nối MCP, bộ đọc nguồn và một số adapter dự án đã
lược bỏ dữ liệu riêng. Repo chưa chứa toàn bộ adapter, cấu hình và state của
Mi đang triển khai. Các tiêu chí dưới đây là cổng nghiệm thu cho toàn hệ thống;
chúng không có nghĩa mọi chức năng đã được cài hoặc kiểm tra trên máy vận hành.

## Phạm vi mã nguồn có thể kiểm tra offline

| Tiêu chí | Bằng chứng cần có |
| --- | --- |
| MCP initialize và thương lượng phiên bản | Client gửi phiên bản hỗ trợ và không hỗ trợ; phản hồi khai báo đúng phiên bản đã triển khai |
| JSON-RPC và vòng đời stdio | JSON lỗi, request sai kiểu, notification, request trước initialize, tool không tồn tại, tool lỗi |
| Hợp đồng công cụ | Kiểm tra kiểu dữ liệu, thuộc tính lạ, độ dài và tham số rỗng trước khi gọi adapter |
| Luồng stdout | Không lẫn `print()` từ adapter Python vào thông điệp JSON-RPC |
| Dấu nhận diện bản chạy | `mi_runtime_info` trả phiên bản và dấu vân tay nguồn được ghi khi process nạp module |
| Đường dẫn dữ liệu riêng | Chặn traversal, symlink thoát phạm vi và đích migration đã tồn tại |
| Migration thất bại | Dọn những tệp do chính lượt nhập tạo ra khi gặp lỗi được xử lý; không ghi đè dữ liệu có trước |
| Snapshot workflow | Kiểm tra cấu trúc trước khi sử dụng; chỉ chạy fixture nội bộ đã giới hạn |
| SQLite | Đọc đúng database trong phạm vi và đóng kết nối sau truy vấn |
| Candidate và quyền công cụ | Không chạm profile live; registry được nhập rõ ràng, có tool filter; quyền MCP/lịch không truyền sang specialist |
| Probe gateway | Phân biệt liveness với readiness; giới hạn thời gian/bytes; không coi HTTP 200 là nghiệm thu app/model |
| Nguồn nghiệp vụ | Giới hạn phân trang phải được công bố; dữ liệu thiếu là unknown; deadline giữ timezone |
| Cập nhật snapshot | Khóa giữa các process, ghi nguyên tử, receipt lỗi/stale và hash đúng snapshot |
| Adapter dự án | Duyệt đúng revision; worker cũ không ghi đè revision mới; provider giả không được dùng state production |

Chạy `python -m unittest discover -s tests -v`. CI chỉ dùng dữ liệu tổng hợp,
không có thông tin đăng nhập và không gọi API ứng dụng thật.

## Cổng nghiệm thu bản vận hành đầy đủ

| ID | Ưu tiên | Điều kiện đạt | Thử nghiệm bắt buộc |
| --- | --- | --- | --- |
| GATEWAY-01 | P0 | Một cơ chế sở hữu vòng đời gateway | Kiểm kê Startup, service và Scheduled Task; restart đồng thời không tạo hai gateway |
| GATEWAY-02 | P0 | Phục hồi có log và readiness | Dừng bất thường trong môi trường thử; kiểm tra exit code, lý do và RPC sau khởi động |
| GATEWAY-03 | P0 | Tôn trọng stop và maintenance | Stop có chủ ý không bị watchdog bật lại; không xóa khóa state để ép chạy |
| MCP-01 | P0 | Danh sách tích hợp có phạm vi rõ | Mỗi app có account alias, server, transport, quyền, chức năng và trạng thái xác minh |
| MCP-02 | P0 | Công cụ chạy qua đúng agent đang phục vụ | Tool list, đọc thật và `mi_runtime_info` qua đúng kênh vận hành; đối chiếu bản triển khai |
| MCP-03 | P0 | Lỗi tích hợp không treo toàn bộ trợ lý | Mất mạng, hết hạn OAuth, tool đổi schema, timeout; xác nhận khả năng phục hồi |
| WRITE-01 | P0 | Ghi đúng đối tượng trong phạm vi đã cấp | Thử ghi có thể hoàn tác vào vùng thử, lưu object ID/receipt và đọc lại đối tượng |
| TASK-01 | P0 | Tạo và cập nhật task thật | Có ID trong nơi quản lý công việc; due time, timezone, người phụ trách và trạng thái đúng |
| TASK-02 | P0 | Task và lịch bền vững | Restart trước, trong và sau lượt chạy; đối chiếu task, run history và kết quả |
| TASK-03 | P0 | Không phát lại tác động khi kết quả chưa rõ | Timeout sau khi provider nhận ghi; dùng idempotency/receipt và đối chiếu trước khi retry |
| MEMORY-01 | P1 | Nhớ và truy xuất đúng phạm vi | Ghi thông tin tổng hợp, restart, truy xuất ở process khác; dữ liệu của workspace khác không bị lộ |
| DELEGATE-01 | P1 | Điều phối và kiểm chứng công việc con | Main giao việc có giới hạn, nhận bằng chứng, xử lý lỗi/timeout và chỉ hoàn tất goal khi kết quả đã xác minh |
| AUTH-01 | P0 | Quyền gắn với người và hành động | Tái sử dụng quyền đã cấp; từ chối người ngoài, nội dung nguồn giả lệnh và hành động vượt quyền |
| APPROVAL-01 | P0 | Duyệt gắn với đúng phiên bản | Sửa nội dung làm hết hiệu lực duyệt cũ; callback cũ hoặc duyệt từ kênh khác không duyệt nhầm |
| STATE-01 | P0 | Dữ liệu thử tách khỏi dữ liệu thật | Dùng ID thật trong luồng thử phải bị chặn; đối chiếu trạng thái trước và sau test |
| CHANNEL-01 | P1 | Nội dung trong chat đầy đủ | Bài dài, Unicode, lỗi attachment, mất mạng giữa các tin, callback lặp |
| MOBILE-01 | P1 | Luồng dùng được trên điện thoại thật | Xem, góp ý, đọc trạng thái và duyệt đúng phiên bản trên thiết bị sử dụng thực tế |
| OBS-01 | P1 | Có thể truy vết công việc và lỗi | Một task nối được request, tool call, provider receipt, phiên bản và kết quả cuối |
| RESTORE-01 | P1 | Khôi phục được dữ liệu và bản chạy | Restore backup trong vùng thử và rollback build có bằng chứng |
| SOAK-01 | P1 | Hoạt động ổn định trong cửa sổ đã thống nhất | Theo dõi liên tục, ghi rõ thời gian, tải, lỗi, restart và công việc đã xử lý |

## Hồ sơ bằng chứng cho mỗi lần thử

Ghi commit/build, môi trường, thời điểm UTC và múi giờ hiển thị, test case,
input tổng hợp hoặc tham chiếu đã giảm dữ liệu, trạng thái mong đợi, trạng thái
thực tế, receipt và người/agent thực hiện. Giữ hồ sơ chứa dữ liệu vận hành ở nơi
riêng; không đưa log, account ID, token hoặc nội dung doanh nghiệp lên repo public.

Mục tiêu “100%” nghĩa là mọi tiêu chí trong phạm vi đã thống nhất đều `PASS` với
bằng chứng, không có lỗi P0/P1 còn mở trong phạm vi đó. Đây không phải bảo đảm
phần mềm sẽ không bao giờ có lỗi ngoài những điều kiện đã kiểm tra.

## Phụ thuộc cần bổ sung trước nghiệm thu đầy đủ

- Mã adapter thực tế và bản lock dependency của môi trường đang dùng.
- Phiên bản OpenClaw cùng schema cấu hình, cơ chế scheduler và adapter ghi đang thực sự dùng; cấu hình candidate phải qua `openclaw config validate` trên bản cài đó.
- Cấu hình MCP đã che bí mật, phiên bản CLI thực tế, chế độ chạy và chủ sở hữu gateway.
- Danh sách ứng dụng cùng các thao tác cần hỗ trợ; mỗi app cần MCP/API và quyền tương ứng.
- Log và dữ liệu chẩn đoán riêng đã rà; quyền kiểm thử trên máy đang chạy hoặc vùng thử tương đương.

“Đã cấu hình”, “probe thành công”, “test tổng hợp đạt” và “đầu-cuối đạt” là bốn
mức bằng chứng khác nhau. Kết nối trong ChatGPT không tự xác nhận Mi có cùng
credentials hoặc cùng quyền truy cập.
