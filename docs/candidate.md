# Vận hành candidate Mi Javis 2.0

Candidate dùng Gateway OpenClaw native trên cổng riêng. Hai agent local có workspace riêng. Agent điều phối chỉ được yêu cầu spawn agent phân tích local. Model hosted là một specialist thêm bằng opt-in, không phải fallback của luồng local. Candidate không nạp cấu hình Gateway đang phục vụ, gắn Telegram, cài daemon hoặc nhập lịch sử riêng.

## Khởi động

```powershell
# Chọn một thư mục mới, ngoài checkout và ngoài state OpenClaw live.
python src/candidate.py --state-dir $CandidateRoot --port 28789
$env:OPENCLAW_STATE_DIR = $CandidateRoot
$env:OPENCLAW_CONFIG_PATH = Join-Path $CandidateRoot 'openclaw.json'
openclaw config validate
openclaw gateway run --bind loopback --port 28789
```

Trong cửa sổ khác, đặt cùng hai biến state/config trước khi gọi CLI candidate.

```powershell
python src/candidate_health.py --port 28789
openclaw agent --agent main --timeout 285 --message 'Synthetic isolated smoke check'
openclaw cron list --all --json
```

Trên Windows, trình tạo candidate giới hạn ACL cho user hiện tại và SYSTEM trước khi ghi cấu hình. Chạy `openclaw security audit` trên đúng profile trước OAuth; xử lý các lỗi quyền tệp nghiêm trọng trước khi lưu credential. Không dùng profile production cho lượt đăng nhập này.

Không coi một lỗi lúc Gateway đang khởi động là lý do restart production. `candidate_health.py` chỉ đọc loopback và retry có giới hạn khi chưa sẵn sàng; không theo redirect hoặc sửa host. Dừng tiến trình candidate bằng chính cửa sổ đã chạy nó. Khi Gateway candidate đã dừng, dùng `openclaw memory index --force` và `openclaw memory search --agent main <query>` trên cùng state để xác minh lại memory.

## Briefing chỉ đọc

Đặt `MI_LEGACY_ROOT` và `MI_PRIVATE_STATE` theo [runbook adapter](runbook.md). Chọn nhãn Asana đã được owner cấp quyền và múi giờ dành cho deadline chỉ có ngày. Mốc này là quy ước xem report, chưa xác định múi giờ từng cửa hàng. Không gửi snapshot cho model hosted.

```powershell
python src/asana_export.py --account $OwnerAccountAlias --timezone $ReportingTimezone --output $PrivateExport
python src/briefing.py $PrivateExport
```

Export giữ giới hạn 3 workspace và một trang 25 task mỗi workspace. Nhãn `partial` báo rằng trang hoặc workspace chưa đọc hết. Dashboard ghi `unknown` cho lĩnh vực chưa có nguồn. Có thể đưa hai bước riêng vào OpenClaw cron sau khi duyệt nguồn và lịch. Với lần kiểm thử, chỉ lập job đọc bản export cục bộ, ở trạng thái disabled, delivery `none`, rồi gọi `openclaw cron run <id> --wait`. Kiểm tra `cron runs` trước khi cân nhắc chạy định kỳ. Không tự gửi bản tổng hợp.

## Reviews và model hosted

`python src/reviews.py --location <verified-location-id> --output <new-private-file>` đọc qua adapter đã có, đối chiếu ID, kèm trạng thái đã phản hồi, và lưu nguồn cho nháp riêng. Không có thao tác đăng.

`src/business_inputs.py` có ba đường đọc: telemetry sync QuickBooks từ bản SQLite được đặt trong thư mục riêng; chỉ số marketing từ adapter Google đã cấp quyền; và snapshot Inventory đã duyệt, tách WH/REST. Telemetry không thay cho sổ giao dịch. Metadata marketing và dữ liệu inventory không được dùng để suy ra những nguồn hoặc location chưa đọc.

`src/operations_watch.py` tái lấy trang Asana được cấp quyền, cập nhật file briefing riêng bằng ghi nguyên tử và chỉ trả số tổng hợp cho native cron. Khi nguồn lỗi, nó giữ nguyên receipt tốt trước đó. Candidate có thể chạy job đã duyệt lúc 08:30 giờ Việt Nam với delivery `none`; đừng dùng job này như lịch production.

Tạo một state candidate mới với `--hosted-model openai/<model>` để đăng ký specialist. Dùng `openclaw models auth login --agent public-specialist --provider openai --method oauth` với hai biến profile candidate. Đăng nhập Codex CLI riêng không chứng minh OpenClaw đã có credential tương thích. Hosted specialist chỉ nhận dữ liệu tổng hợp hoặc công khai đã được duyệt, không có fallback từ agent local và không có truy cập adapter hoặc workspace của agent local. Không nối kênh production để thử tuyến này.

Browser candidate dùng profile Chrome do OpenClaw quản lý, CDP riêng, headless, sandbox bật, không import profile đang dùng và khóa đánh giá JavaScript. Profile QA chỉ cho phép hostname công khai được liệt kê. Không bật private-network hoặc attach vào browser thật để làm test.

## Nghiệm thu đợt đầu

| # | Luồng | Bằng chứng và giới hạn |
| --- | --- | --- |
| 1 | Gateway và agent native | Gateway loopback riêng trả 200; agent trên candidate trả marker tổng hợp. Live Gateway vẫn trả 200. |
| 2 | Hybrid model | Cấu hình specialist native hợp lệ; lần gọi payload tổng hợp bị chặn vì thiếu xác thực provider. |
| 3 | Bộ nhớ và dreaming | Đã lập chỉ mục và truy xuất memory tổng hợp từ hai tiến trình CLI riêng; job dreaming native xuất hiện với delivery none. Chưa xác minh một sweep thăng hạng memory thật. |
| 4 | Goals và multi-agent | Hai agent đã được OpenClaw nhận. Chưa xác minh một goal và lượt spawn hoàn chỉnh. |
| 5 | Asana và deadline | Đọc dữ liệu thật qua quyền chỉ đọc, lập bản briefing riêng. Kết quả có giới hạn phân trang. |
| 6 | Lịch và kiểm tra sức khỏe | Native cron chạy briefing thật, có receipt không yêu cầu gửi. Candidate-only Operations Watch chạy hằng ngày, delivery none. |
| 7 | Google Reviews | Đọc lại một ID review thật của location đã cho phép; kết quả đã có phản hồi. Không đăng thử. |
| 8 | Kế toán và email | Probe Drive, Gmail đọc và quyền gửi; snapshot telemetry QuickBooks không có kết quả cho phạm vi thử. Chưa đối chiếu invoice với giao dịch posted. |
| 9 | Browser, desktop, IT | Chrome managed đọc trang công khai đã cho phép; kiểm tra từ chối hostname ngoài phạm vi đã đạt. Chưa cấp quyền desktop hoặc sửa hệ thống tự động. |
| 10 | Inventory, Marketing và kênh | Inventory kiểm thử cách ly: WH bằng 0, REST chưa có dữ liệu vẫn unknown. Google Business Profile có metrics thật; GA4/Search Console chưa đọc được. Live Telegram chưa chuyển vào candidate. |
