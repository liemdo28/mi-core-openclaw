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

## Asana Writer trong Code Mode của main

Dùng handle từ catalog. OpenClaw chuyển tên gốc của công cụ MCP thành tên hàm trong Code Mode.

```javascript
const matches = await catalog.search("mi_asana_audit_task", { limit: 8 });
const writers = matches.filter(tool => tool.source === "mcp" && tool.toolName === "mi_asana_audit_task");
if (writers.length !== 1) throw new Error("Expected one Asana audit writer");
return await writers[0]({ operation: "read", run_id: "the-approved-run" });
```

Nghiệm thu trong project thử đã duyệt theo thứ tự tạo → đọc → cập nhật → đọc lại. Giữ một run ID, đặt hạn có offset cho hai lần ghi và đối chiếu cùng task ID cùng hạn UTC ở từng lần đọc. Lưu biên nhận tạo, biên nhận cập nhật và trace của phiên main. Khi chưa rõ một thao tác ghi đã thành công hay chưa, đối chiếu sổ biên nhận và Asana trước khi gọi lại.

## Nghiệm thu Gmail Send trong Code Mode của main

Đăng ký `src/gmail_audit_sender.py` làm server MCP stdio riêng và chỉ cấp tool `mi_gmail_audit_send` trong thời gian nghiệm thu. Cấu hình riêng cung cấp `MI_LEGACY_ROOT`, `MI_GMAIL_AUDIT_STATE` (thư mục riêng đã có), `MI_GMAIL_AUDIT_ACCOUNT` và một `MI_GMAIL_APPROVED_RUN_ID` mới được owner duyệt. Gmail Send và Gmail Read dùng hai grant riêng của cùng một hộp thư.

Trong Code Mode, tìm `mi_gmail_audit_send` bằng `catalog.search`, lọc đúng tên tool gốc và gọi đúng một handle với `run_id`. Adapter dùng tiêu đề `MI-GMAIL-SEND-AUDIT-<run_id>` và nội dung thử cố định. Tra tiêu đề đó với `in:inbox` qua Gmail Read và đối chiếu ID thư cùng nhãn `INBOX`. Khi chưa rõ kết quả gửi, dùng truy vấn đối chiếu vì reservation đã chặn gửi lại. Lưu biên nhận và ID nội bộ, sau đó gỡ server thử khỏi cấu hình.

## Kiểm tra bản mã trước khi đưa vào runtime

Chạy bộ kiểm thử tổng hợp và xem danh mục khả năng:

```powershell
python -m pip install -r requirements-runtime.txt
python -m compileall -q src tests
python -m unittest discover -s tests -v
python src/bridge.py runtime-info
```

Lưu `build.source_digest_at_start`, version và kết quả test trong hồ sơ riêng.
Dấu vân tay được chụp lúc module nạp vào process. Chỉnh file trên đĩa không
làm một process đang chạy nhận mình đã nạp bản mới. Sau triển khai, gọi
`mi_runtime_info` từ chính cuộc hội thoại/kênh đang vận hành và so sánh digest;
chỉ chạy CLI ở một process mới chưa chứng minh gateway đã dùng bản đó.

MCP trong bản này dùng handshake `initialize` rồi
`notifications/initialized` trước `tools/list` hoặc `tools/call`. Xem ví dụ
đầy đủ trong README. Lỗi JSON-RPC, lỗi tham số công cụ và lỗi thực thi adapter
được báo theo các loại khác nhau; không dùng sự có mặt của JSON làm dấu hiệu
công cụ đã thành công.

## Kiểm tra theo thứ tự

1. Kiểm tra offline trước. Xác nhận MCP trả danh mục tool và `mi_runtime_info` sau handshake dù chưa đặt đường dẫn riêng.
2. Kiểm tra file mẫu tại chỗ. `python src/bridge.py test-live-reads` là bước tùy chọn cho operator đã cấp quyền đọc: lệnh chạy các fixture trình duyệt và gọi API thật hoặc làm mới OAuth. Không dùng lệnh này trong CI công khai.
3. Nếu cần nhập bộ nhớ cũ, chạy `python src/bridge.py migrate <workspace-riêng>` sau khi sao lưu và xem lại quyền. Lệnh kiểm tra cấu trúc và đường dẫn trước khi ghi, từ chối đích đã tồn tại, và dọn tệp mới của lượt nhập nếu gặp exception. Đây chưa phải giao dịch nguyên tử giữa nhiều thư mục khi mất điện hoặc process bị kill; sau sự cố phải kiểm tra đích trước khi chạy lại. Lệnh không tự bật workflow. Với workspace đã có `MEMORY.md`, hợp nhất thủ công sau review thay vì ghi đè.
4. Kiểm tra nhận và trả tin trên kênh riêng, rồi dùng dữ liệu tổng hợp để thử tool có phê duyệt. Tách kết quả probe, đọc có quyền và nghiệm thu trọn luồng.
5. Kiểm tra Google Reviews qua kết nối Business Profile đang hoạt động; nếu refresh OAuth bị từ chối, để owner đăng nhập lại. Dừng ở bản nháp. Không chạy lại hoặc tự bật lịch cũ để kiểm tra.

Script `scripts/start-ollama.ps1` nhận tham số `-ModelsDirectory` và tùy chọn `-OllamaPath`, `-Port`, không đổi thiết lập toàn hệ thống hoặc tự đăng ký chạy cùng Windows. Đối chiếu phiên bản thực tế với [hướng dẫn cài OpenClaw](https://docs.openclaw.ai/install) và [thiết lập Telegram](https://docs.openclaw.ai/channels/telegram).

## MCP và quyền sở hữu gateway

Trước thao tác trên máy vận hành, ghi `openclaw --version` và đối chiếu
`--help` của chính bản cài. Tài liệu online có thể mới hơn bản trên máy.
Theo [registry CLI](https://docs.openclaw.ai/cli/mcp/registry):

- `mcp list`, `show`, `status` và `doctor` không có `--probe` là kiểm tra cấu hình;
  chúng không chứng minh kết nối thật.
- Khi gateway đang sở hữu state, `mcp add --no-probe` lưu qua cơ chế quản lý
  hiện có. `probe`, `doctor --probe` và probe mặc định của `add` cần chế độ offline.
- `mcp reload` chỉ giải phóng runtime trong process CLI hiện tại. Process
  gateway khác cần cơ chế reload/restart của chính nó và kiểm tra build sau đó.

Không xóa khóa state hoặc chạy thêm gateway để vượt lỗi ownership. Không thay
toàn bộ cấu hình bằng một bản xuất đã che token. Giữ cơ chế quyền và secret
của bản đang dùng; token thật không thuộc repo.

## Điều tra và khôi phục gateway trên Windows

Kiểm kê Startup, Scheduled Task, service, process và profile/state path để
xác định một chủ sở hữu vòng đời. Đọc exit code, signal và stderr từ supervisor
cùng log ứng dụng và lịch sử hệ điều hành. PID tồn tại, cổng mở hoặc Scheduled
Task trả thành công chưa đủ chứng minh RPC và tác vụ vẫn chạy.

Tài liệu [Windows](https://docs.openclaw.ai/platforms/windows) mô tả
`gateway/task-supervisor`; tài liệu [diagnostics](https://docs.openclaw.ai/gateway/diagnostics)
mô tả gói chẩn đoán cục bộ. Nếu `--help` của phiên bản cài xác nhận hỗ trợ, dùng:

```powershell
openclaw --version
openclaw gateway status --json
openclaw mcp status --verbose --json
openclaw gateway diagnostics export --output openclaw-diagnostics.zip
```

Giữ gói chẩn đoán ở nơi riêng và rà trước khi chia sẻ. Không commit bundle,
cấu hình người dùng, log hoặc dump bộ nhớ vào repo public.

Nếu cần supervisor/watchdog, nghiệm thu cả readiness/RPC, chống chạy trùng,
thời gian chờ khởi động, backoff, log và chế độ maintenance. Kiểm thử phục hồi
trong môi trường thử trước khi đổi cơ chế của máy vận hành. Repo này không
tự cài Scheduled Task hoặc thay chủ sở hữu gateway.

## Giới hạn phải tiếp tục audit

Adapter là mã Python được operator tin cậy, không nằm trong sandbox. Chuyển
stdout sang stderr giữ luồng MCP sạch nhưng không cô lập quyền của adapter.
Nếu import adapter thất bại, bridge yêu cầu process mới trước khi thử lại:
khôi phục vài module trong cache không thể hoàn tác helper đã import hoặc
tác dụng phụ khác của Python. Thay cấu hình runtime cũng cần process mới.
Các lời gọi mạng còn phụ thuộc timeout/cancel của adapter và host; một thread
Python bị treo không thể được chứng nhận đã dừng chỉ bằng timeout phía client.

Đối chiếu [cổng nghiệm thu](acceptance.md) cho task, lịch, quyền ghi và các kênh
thật. [Scheduler của OpenClaw](https://docs.openclaw.ai/automation/cron-jobs/how-it-works)
có cơ chế lưu và phục hồi lần chạy, nhưng không bảo đảm mọi tác động tool bị
ngắt đều chỉ xảy ra một lần. Với ghi dữ liệu hoặc gửi nội dung, lưu receipt và
đối chiếu kết quả phía provider trước khi thử lại khi kết quả chưa rõ.
