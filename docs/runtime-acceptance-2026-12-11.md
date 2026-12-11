# Mi Javis: kết quả runtime và lượt nghiệm thu tiếp theo

## Nguồn và phạm vi

Ngày ghi nhận: **2026-12-11**, múi giờ hiển thị `Asia/Ho_Chi_Minh` (UTC+07:00).
Phạm vi là toàn bộ Mi: ứng dụng, công việc, lịch, bộ nhớ, điều phối và vận hành.
RAW là một adapter dự án.

Có hai nguồn bằng chứng riêng:

- **Kiểm tra trực tiếp tại repo/CI:** mã ở commit
  `1d013c1fa23bf81520fd6fafd2e68292e7fea11a`, 162 test offline không skip;
  [workflow push](https://github.com/liemdo28/mi-core-openclaw/actions/runs/48727737996)
  và [workflow PR](https://github.com/liemdo28/mi-core-openclaw/actions/runs/48727743493)
  đều thành công với Ubuntu/Windows, Python 3.11/3.13.
- **Báo cáo từ operator trên Windows:** các kết quả runtime trong bảng dưới.
  Phiên audit repo chưa trực tiếp điều khiển máy đó hoặc nhận tool trace,
  actual digest và provider receipt. Không đưa tài khoản, token, nội dung
  doanh nghiệp hay đường dẫn máy cá nhân vào tài liệu công khai này.

Đây là bản ghi theo thời điểm, không thay thế [cổng nghiệm thu](acceptance.md).
Một lần đọc mẫu thành công chỉ đóng ca thử tương ứng; các phần còn thiếu của
cổng tổng hợp tiếp tục mở. Bản bridge được cập nhật không có nghĩa toàn bộ PR,
candidate, cấu hình và adapter dự án đã cùng được triển khai.

## Kết quả operator đã báo cáo

| Ca kiểm tra | Kết quả được báo cáo | Đường gọi và giới hạn |
| --- | --- | --- |
| Gateway | OpenClaw `2026.12.6 (d2bdde9)`, loopback, RPC thành công; chạy qua Windows Scheduled Task | Xác nhận lần kiểm tra đó; chưa có thử nghiệm phục hồi |
| Nhận diện `mi-javis` | Bridge `1.1.0`; digest tiến trình khớp bản đã kiểm thử | Đã gọi qua Gateway đang phục vụ theo báo cáo |
| Kết nối và Asana | Danh sách kết nối đọc được; Asana `LIVE_READ_OK` | Đã gọi qua Gateway đang phục vụ theo báo cáo |
| Đọc Gmail/Drive/Asana/GitHub | 3 kết quả Gmail, 5 tệp Drive, 5 task Asana, metadata 2 repo GitHub | Báo cáo có kiểm tra trực tiếp qua stdio; chưa có trace xác định đường gọi của từng mẫu hoặc bao phủ mọi account |
| OAuth cho Gmail gửi | Refresh thành công | Chưa gửi thư; chưa xác nhận thao tác gửi được cung cấp cho agent |
| Workflow và Excel | 4 kế hoạch hợp lệ; đọc đúng ô B2 của workbook mẫu | Validator/fixture; chưa chứng minh workflow ứng dụng hoặc sửa Excel tùy ý |
| `mi-raw` | MCP phản hồi; `raw_status` đọc bản sao dữ liệu và sandbox | Adapter vẫn là bản cũ; chưa nghiệm thu hợp đồng revision mới qua chat |
| Phân tách code và state | Cài bridge vào chỗ không phù hợp bị từ chối; chuyển mã sang thư mục riêng rồi đọc thành công | Adapter được tìm thấy trong runtime Mi riêng; không cần tiếp tục tìm thư mục cũ đã không tồn tại |
| Watchdog | Có tác vụ mỗi 5 phút, lần gần nhất trả mã 0 | Chưa thử recovery, chống trùng process hoặc intentional stop |

RAW thật chưa chạy hoặc đăng theo báo cáo. Không dùng kết quả sandbox để
ghi nhận thay đổi production.

### Phạm vi của dấu nhận diện bridge

[`src/runtime_info.py`](../src/runtime_info.py) chụp SHA-256 của đúng ba tệp:
`bridge.py`, `mcp_protocol.py`, `runtime_info.py`. Nó không đo private adapter,
dependency, registry, policy, model, cấu hình scheduler hoặc `mi-raw`.

Digest tham chiếu được tính trực tiếp từ ba tệp tại commit nêu trên:

```text
8eba3eaa0a4d599698bbbec43461e8adcb132a15671581ec383577b895bef871
```

Đây là giá trị của checkout được audit, không phải chuỗi actual digest đã
nhận từ máy Windows. Lưu phản hồi runtime có timestamp/process identity trong
hồ sơ riêng để đối chiếu chính xác. Giữ cách phân biệt này khi nâng build.

## Phần chức năng còn phải xác định

Bridge `1.1.0` công bố `external_writes: false`, `task_creation: false`,
`scheduled_execution: false`, với phạm vi `THIS_MCP_BRIDGE_ONLY`.
Danh mục của nó không có công cụ tạo/cập nhật task. Điều này chưa kết luận
khả năng của toàn Mi: agent có thể nhận tool native hoặc MCP khác.

Candidate trong [`src/candidate.py`](../src/candidate.py) tạo cấu hình cho
goal, delegation và memory native; scheduler chỉ được cấp khi bật
`--enable-automation`. Cấu hình candidate trong repo chưa
chứng minh agent live đã được cấp hoặc thực thi các tool đó. Goal nội bộ,
task Asana và job chạy theo lịch là ba đối tượng khác nhau; mỗi đối tượng
cần ID và bằng chứng đọc lại riêng.

| Cổng | Tiến độ từ báo cáo mới | Phần còn mở |
| --- | --- | --- |
| MCP-01/02 | Có bridge identity và một số lần đọc, trong đó có lời gọi Gateway | Catalog hiệu lực của agent, account/scope, các đường gọi chưa rõ, độ đầy đủ theo từng nguồn |
| MCP-03 | Chưa có kết quả lỗi có kiểm soát | Timeout, OAuth lỗi, schema lỗi, adapter treo và phục hồi |
| WRITE-01, TASK-01 | Chưa có bằng chứng tạo/cập nhật task trên ứng dụng bên ngoài | Writer thực tế, destination thử, object ID và đọc lại các trường |
| TASK-02/03 | Chưa có job/run receipt hoặc thử restart | Bền vững qua restart; đối chiếu tác động trước retry khi kết quả chưa rõ |
| MEMORY-01, DELEGATE-01 | Chưa có bằng chứng runtime mới | Truy xuất ở phiên khác/restart; main kiểm chứng kết quả agent con |
| GATEWAY-01/02/03 | Biết Scheduled Task và watchdog tồn tại | Một chủ sở hữu, chống trùng, crash recovery, maintenance và stop có chủ ý |
| AUTH-01, OBS-01 | Chưa có bằng chứng đủ cho cả cổng | Quyền theo người/hành động, tool trace và provider receipt nối được với yêu cầu |
| APPROVAL-01, STATE-01, CHANNEL-01, MOBILE-01 | Có đọc bản sao/sandbox của adapter dự án cũ | Luồng revision mới, cách ly đầy đủ và kiểm tra kênh/thiết bị thật |
| RESTORE-01, SOAK-01 | Chưa có kết quả mới | Khôi phục bản sao và theo dõi trong cửa sổ vận hành được ghi rõ |

## Lượt tiếp theo trên Windows: hoàn thành một công việc thật có thể kiểm chứng

Thực hiện trong phiên agent đang có quyền đọc runtime tại máy. Đọc schema/help
của OpenClaw đã cài trước khi chọn lệnh. Tất cả ca nghiệm thu khả năng của Mi
phải đi qua chính Gateway/agent đó; connector của một ứng dụng chat khác không
thay thế được bằng chứng này.

### 1. Lấy danh mục tool thực sự được cấp cho main

Thu native tools và MCP tools từ runtime; lưu tên và input schema của tool
goal, task writer, scheduler, memory, delegation. Không lấy câu trả lời văn
xuôi tự liệt kê khả năng của model làm catalog. Đối chiếu agent/profile,
allow/deny, account alias và quyền tại chỗ; giữ credential riêng.

Trả một bảng: **app/account alias → tool/server → đọc/ghi → phạm vi → bằng
chứng**. Ghi rõ thiếu tool, bị policy chặn, thiếu credential và thao tác chưa
triển khai. Đối chiếu quyền hiệu lực theo
[tool policy chính thức](https://docs.openclaw.ai/gateway/config-tools/tool-policy)
và schema của bản đang chạy.

Nếu đã có writer phù hợp, dùng nó. Nếu chưa có writer Asana, đọc tĩnh
`connected_services.py`, `operator_access.py`, các helper nội bộ trực tiếp
và manifest dependency trong runtime adapter đã xác định. Chia sẻ phần source
cần sửa sau khi rà bí mật; không cần gửi lại bridge trước cập nhật. Chưa giả
định quyền đọc hiện tại bao gồm quyền ghi.

### 2. Tạo, đọc lại và cập nhật một task Asana tổng hợp

Chọn đúng destination thử riêng nằm trong phạm vi được cấp, dùng title
`MI-AUDIT-TASK-<run_id>`, nội dung tổng hợp và không thêm người nhận, follower
hoặc assignee khác. Nếu destination chưa xác định được, chuẩn bị payload và
ghi đúng destination/account còn thiếu thay vì chọn project kinh doanh tùy ý.

Qua agent đang phục vụ, tạo một task, lưu provider ID/URL/receipt, đọc lại,
cập nhật nội dung hoặc hạn trên **cùng ID**, rồi đọc lại lần nữa. Với hạn có
giờ, ghi timezone và giá trị UTC provider lưu; với hạn chỉ có ngày, giữ đúng
semantics ngày. Chỉ thử các trường tool/provider thực sự hỗ trợ.

Giữ task thử có nhãn và ID trong biên bản để kiểm tra tiếp. Nếu writer chưa
tồn tại, bổ sung thao tác hẹp trong integration hiện có: account/project scope,
kiểm tra tham số, receipt riêng và reconciliation khi kết quả không rõ. Chưa
bật retry ghi tự động trước khi biết provider có idempotency hoặc có cách
đối chiếu chắc chắn đối tượng đã tạo. Kiểm thử lỗi bằng provider giả trước;
provider thật chỉ dùng destination thử đã xác định.

### 3. Kiểm tra goal, delegation, memory và lịch native

- Tạo/cập nhật/đọc lại một goal tổng hợp nếu tool có trong catalog; lưu ID
  riêng, không dùng nó thay bằng chứng task Asana.
- Giao một việc đọc/phân tích tổng hợp có giới hạn cho analyst. Main nhận
  kết quả, kiểm tra nguồn/kết quả và ghi trạng thái cuối; kiểm tra quyền con
  theo policy đã công bố.
- Ghi một dữ kiện tổng hợp trong memory thử rồi truy xuất ở phiên mới không
  mang dữ kiện đó trong prompt. Kiểm tra qua restart ở profile thử sau đó.
- Dùng scheduler native tạo một job chạy một lần, nội dung chỉ đọc task thử
  hoặc marker tổng hợp. Ghi lịch với `Asia/Ho_Chi_Minh`, thời gian UTC và
  timezone thực tế của runtime. Chọn chế độ không gửi ra kênh ngoài theo
  schema cài đặt, lưu job ID, lần chạy và kết quả; tránh delivery mặc định.
  Dừng ở trạng thái cấu hình sẵn nếu không xác định được chế độ delivery.

Trong profile thử, kiểm tra restart trước lịch, lúc thực thi và sau khi có
kết quả. Mỗi ca phải đối chiếu job, run history, task/marker và receipt. Dùng
profile thử cùng build/policy liên quan; chỉ sao chép dữ liệu tổng hợp cần
thiết, không trỏ profile thử vào state production. Ghi rõ ca nào chạy trên
live, ca nào trên profile thử; kết quả profile thử không tự đóng ca live.

Theo [cơ chế phục hồi scheduler](https://docs.openclaw.ai/automation/cron-jobs/how-it-works),
history/recovery của job không bảo đảm mọi tác động tool bị ngắt chỉ xảy ra
một lần. Thử tình huống provider đã nhận ghi nhưng client chưa có kết quả
trong vùng thử; tra cứu/reconcile trước retry. Nếu chưa thể xác định kết quả,
ghi trạng thái cần đối chiếu, không gửi lại mù.

### 4. Kiểm tra watchdog hiện có

Đọc action/script, principal, trigger, restart/backoff, multiple-instance
policy và log của tác vụ; kiểm kê các entry Startup/service cùng quản lý
gateway. Xác định cách phân biệt gateway hỏng với operator chủ ý dừng để bảo
trì. Thử recovery trong môi trường thử, gồm RPC sau khởi động, chỉ một process
phục vụ đúng profile, job đang làm và log nguyên nhân.

Kiểm tra maintenance/intentional stop riêng: tác vụ giám sát phải tôn trọng
trạng thái này. Chưa dùng lệnh kill gateway live để thay cho bài thử profile
riêng. Mã thoát 0 của watchdog không thay thế các bằng chứng trên.

## Kết quả bàn giao của lượt tiếp theo

Trả một báo cáo gọn gồm catalog, build, môi trường live/thử, thời điểm, tool
trace tham chiếu, goal/task/job ID, readback và các trạng thái theo
[acceptance.md](acceptance.md). Tách các ca `PASS`, `FAIL`, `BLOCKED`,
`NOT_TESTED`; ghi nguồn operator hoặc người kiểm chứng. Dữ liệu riêng và
receipt đầy đủ ở hồ sơ cục bộ, repo chỉ nhận mã đã rà và kết luận giảm dữ liệu.

Gửi email, đăng nội dung và thông báo cho người khác cần yêu cầu cụ thể về
nội dung/người nhận trước khi kiểm thử hành động đó. Đợt nghiệm thu này tập
trung vào task tổng hợp, tool native và vận hành; trạng thái Gmail gửi tiếp
tục là chưa kiểm thử.
