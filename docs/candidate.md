# Vận hành candidate Mi Javis 2.0

Candidate là cấu hình OpenClaw riêng để kiểm chứng toàn bộ Mi: model, bộ nhớ, goals, phối hợp agent, MCP và lịch chạy. Trình tạo chỉ ghi state mới; không khởi động Gateway, đọc cấu hình live, nhập credential từ live, liên hệ MCP, tạo job, gắn Telegram hay cài daemon. Đây chưa phải bằng chứng Mi đã kết nối các ứng dụng hoặc đạt nghiệm thu production.

## Những thay đổi so với candidate cũ

| Bề mặt | Mặc định mới | Opt-in và giới hạn |
| --- | --- | --- |
| MCP ứng dụng | Không có registry, `bundle-mcp` bị deny | `--mcp-registry` nhập file riêng đã được operator chọn; main được phép khám phá các tool trong bộ lọc. Cần xác thực và kiểm chứng riêng từng account/action. |
| Lịch native | `cron.enabled: false`; tool `automations`/`cron` bị deny | `--enable-automation` bật scheduler và đúng tool `automations`; không tạo job nào. |
| Dreaming | Tắt, kể cả khi bật automation | Đợt audit này không tự bật job consolidation. Lưu/truy xuất memory không chứng minh dreaming đã chạy. |
| Agent | Main và local-analyst dùng model local, không fallback | Analyst bị deny MCP, automation và spawn. Hosted specialist chỉ thêm bằng `--hosted-model`, có cùng deny và không tự nhận dữ liệu riêng. |
| Browser | Tắt | `browser_policy()` chỉ là helper QA; chưa được áp dụng bởi trình tạo. |

`get_goal`, `create_goal`, `update_goal` quản lý tiến độ nội bộ. Scheduler native quản lý lượt chạy theo lịch. Tạo task Asana/ứng dụng khác cần đúng tool viết của MCP ứng dụng, account và phạm vi được cấp; ba khả năng này không thay thế nhau.

## Tạo state riêng

Dùng đường dẫn tuyệt đối, thư mục cha đã tồn tại và do operator kiểm soát. State đích phải mới, nằm ngoài checkout, state/config/workspace live và các mặc định home/profile được chọn qua môi trường. Trình tạo từ chối symlink, junction, reparse point và đường dẫn chứa `..`. Giữ các selector live đang có trong môi trường trong bước này để kiểm tra xung đột trước khi chuyển shell sang candidate.

```powershell
$RepoRoot = (Get-Location).Path
$CandidateRoot = 'C:\MiPrivate\mi-candidate-20261211'
python (Join-Path $RepoRoot 'src/candidate.py') --state-dir $CandidateRoot --port 28789
if ($LASTEXITCODE -ne 0) { throw 'Candidate creation failed; stop here.' }
```

Trên POSIX, root/workspace có mode `0700`, file `0600`. Trên Windows, mọi root/workspace/file vừa tạo được đặt owner là user hiện tại và DACL được bảo vệ chỉ có user/SYSTEM, trước khi ghi nội dung riêng. Trình tạo thay đúng DACL của entry mới, không dựa vào quyền kế thừa hoặc chỉ xóa vài grant đã biết; nó không đổi owner/ACL của registry nguồn. Nếu ghi lỗi, trình tạo dọn những entry do chính lượt đó tạo; không xóa entry lạ hay đường dẫn đã bị thay thế. Nếu còn thư mục sau lỗi, operator kiểm tra riêng phần còn lại trước khi chạy lại bằng đường dẫn mới. Đây là cách ly state bằng đường dẫn/quyền tệp, không phải sandbox hệ điều hành cho chương trình MCP.

## Nhập MCP có chủ đích

Tạo **một file riêng bên ngoài checkout và state live**, không trỏ thẳng vào `openclaw.json` production. File phải là regular file do user hiện tại sở hữu, không hardlink/symlink; POSIX không được cấp quyền group/other, Windows chỉ được cấp quyền user hiện tại và SYSTEM. Trình tạo chỉ kiểm tra quyền của file nguồn, không tự sửa ACL của nó.

Định dạng import là `{"servers": {"ten-server": {...}}}`. Đây là subset có chủ đích:

- `stdio`: `command`, `args`, `env`, một trong `cwd`/`workingDirectory` với đường dẫn tuyệt đối. Trình tạo không thực thi command. Khi Gateway sử dụng server, command chạy bằng quyền của operator; cần kiểm tra executable, dependency và môi trường trước đó.
- Remote: bắt buộc chọn `transport: "streamable-http"` hoặc `"sse"`; HTTPS có xác minh TLS, hoặc HTTP ở `127.0.0.1`, `localhost`, `::1`. Import từ chối credential trong URL, query, fragment và `sslVerify: false`.
- Mỗi server bắt buộc có `toolFilter.include` không rỗng; dùng tên raw thực tế từ server. `exclude` có thể thu hẹp thêm. `"*"` là lựa chọn cho phép toàn bộ tool của server, cần chủ đích rõ ràng.
- Có thể cung cấp `headers` hoặc `auth: "oauth"` cùng `oauth.identity: "shared"` và `scope`. Không trộn OAuth với static Authorization header. Import này chưa hỗ trợ per-requester OAuth, auth-profile tham chiếu, mTLS và các field ngoài subset. Các `${ENV}` được giữ nguyên, không được trình tạo đọc hay thay thế.
- `enabled`, `supportsParallelToolCalls` phải là boolean. Request timeout mặc định 30 giây, giới hạn 100–300.000 ms; connection timeout mặc định 10 giây, giới hạn 100–60.000 ms. Registry tối đa 128 KiB và 64 server; duplicate JSON key và cấu trúc quá sâu bị từ chối. Timeout là cấu hình cho OpenClaw/adapter, không chứng nhận mọi provider đã thực thi đúng deadline.

Lệnh sau tạo candidate mới với registry operator đã chuẩn bị; không liên hệ server trong lúc tạo:

```powershell
python (Join-Path $RepoRoot 'src/candidate.py') --state-dir $CandidateRoot --port 28789 --mcp-registry $PrivateRegistry --enable-automation
```

Main được `bundle-mcp`; local-analyst và public-specialist có deny rõ ràng để chặn grant kế thừa. Projection Codex cũng giới hạn `agents: ["main"]`; metadata Codex không thay thế tool policy ở runtime khác. Không có file registry riêng hay credential mẫu được lưu vào repo. Nguồn cấu hình và semantics chính thức: [MCP configuration](https://docs.openclaw.ai/gateway/config-extensions), [transports/OAuth](https://docs.openclaw.ai/cli/mcp/transports), [tool policy](https://docs.openclaw.ai/gateway/config-tools/tool-policy).

Import connector không tự cấp quyền cho mọi hành động. AGENTS của main yêu cầu tiếp tục việc đã được cấp quyền, xác minh kết quả, xem nội dung ngoài là dữ liệu và đối chiếu trạng thái/receipt trước khi xử lý một lần viết có kết quả chưa rõ. Không tự thử gửi email/tin nhắn hoặc đăng nội dung khi chưa có yêu cầu cho hành động đó.

## Chạy đúng instance

Mọi shell gọi CLI phải chọn cùng candidate. Môi trường process có thể ưu tiên hơn file config; xem [environment variables](https://docs.openclaw.ai/help/environment). Sau khi tạo thành công, dùng shell dành riêng cho candidate, giữ credential cần thiết trong môi trường riêng của nó. Không sửa `$HOME` hoặc cấu hình shell chung.

```powershell
# Đặt lại các biến này trong TỪNG cửa sổ CLI candidate.
$env:OPENCLAW_HOME = $CandidateRoot
$env:OPENCLAW_STATE_DIR = $CandidateRoot
$env:OPENCLAW_CONFIG_PATH = Join-Path $CandidateRoot 'openclaw.json'
$env:OPENCLAW_WORKSPACE_DIR = Join-Path $CandidateRoot 'workspace'
$env:OPENCLAW_GATEWAY_PORT = '28789'
$env:OPENCLAW_LOAD_SHELL_ENV = '0'
foreach ($Name in @('OPENCLAW_PROFILE', 'OPENCLAW_GATEWAY_URL', 'OPENCLAW_GATEWAY_TOKEN',
                    'OPENCLAW_GATEWAY_PASSWORD', 'OPENCLAW_INCLUDE_ROOTS', 'OPENCLAW_GIT_DIR')) {
    Remove-Item "Env:$Name" -ErrorAction SilentlyContinue
}
Set-Location $CandidateRoot
openclaw --version
openclaw config validate
if ($LASTEXITCODE -ne 0) { throw 'Installed OpenClaw rejected candidate config; stop here.' }
openclaw security audit
# Sau khi xử lý lỗi quyền tệp và xác minh cổng/instance:
openclaw gateway run --bind loopback --port 28789
```

Không coi cấu hình được Python tạo thành công là schema đã hợp lệ trên OpenClaw đang cài. Ghi lại version/build và kiểm tra `--help` của đúng bản đó. Không chạy `doctor --fix`, restart hay service-management vào instance live để sửa candidate. Cổng 28789 phải được đối chiếu process sở hữu; probe HTTP không chứng minh danh tính process.

Model mặc định là `mi-javis-local:latest` qua `http://127.0.0.1:11435`; phải có model/service thực tế tương thích. `contextWindow` (metadata model), `contextTokens` (giới hạn input) và `num_ctx` (tham số Ollama) có ý nghĩa khác nhau; các số trong config chưa chứng minh model thật hỗ trợ context/tool calling. Tham khảo [custom providers](https://docs.openclaw.ai/gateway/config-tools/custom-providers) và [Ollama advanced](https://docs.openclaw.ai/providers/ollama/advanced).

Hosted specialist là opt-in bằng `--hosted-model openai/<model>`. Xác minh model và phương thức auth trên OpenClaw đang cài; tham khảo `openclaw models auth login --help`. Credential Codex CLI riêng không chứng minh provider OpenClaw đã xác thực. Chỉ chuyển dữ liệu public/synthetic hoặc dữ liệu đã được cho phép rõ ràng tới specialist; không có fallback local → hosted.

## Health và nghiệm thu thật

Trong shell đã chọn candidate:

```powershell
python (Join-Path $RepoRoot 'src/candidate_health.py') --port 28789 --attempts 3 --timeout 4
openclaw agent --agent main --timeout 285 --message 'Synthetic isolated smoke check: return MI-CANDIDATE-OK'
openclaw cron list --all --json
```

Probe đọc `/healthz` và `/readyz`, cần JSON đúng dấu hiệu liveness/readiness, không chấp nhận một trang HTML chỉ vì trả 200. Kết quả thành công là `gateway-ready`, scope `gateway-http-probes-only`; `model`, `mcp`, `workflow` vẫn là `NOT_RUN`. Exit code 0 chỉ phản ánh hai probe này. Timeout tổng của từng GET tối đa 4 giây, tối đa 5 lượt, tối đa 3 giây giữa lượt; wire response tối đa 32 KiB, JSON body 16 KiB. Không proxy, redirect, tự restart hay thông báo ra ngoài.

OpenClaw phân biệt liveness, startup và readiness; `/healthz` 200 không đủ. Readiness vẫn cần được bổ sung bằng lượt model/MCP thật và kiểm tra actor, account, quyền, dữ liệu trả về. Cần kiểm chứng schema probe trên bản host; response lạ sẽ bị từ chối thay vì được ghi nhận thành công. [Health checks](https://docs.openclaw.ai/gateway/health).

| Mục | Bằng chứng phải có trên host |
| --- | --- |
| Instance và model | PID/cổng/state/config đúng candidate; agent trả marker, không fallback ngoài dự kiến. |
| MCP theo từng app/account | Danh sách tool đúng filter; auth đúng account; truy vấn nhỏ có nguồn; analyst/specialist không thấy tool đó. Gateway khởi động với registry có thể bắt đầu discovery/khởi chạy stdio, nên chỉ start sau khi kiểm tra registry. |
| Viết/task ngoài ứng dụng | Với hành động đã được cấp quyền: tạo một đối tượng thử đúng nơi, đọc lại ID/trạng thái; mất phản hồi thì đối chiếu receipt trước khi retry; không tạo trùng. |
| Goals và subagent | Goal được cập nhật/đọc lại; một bounded spawn tới analyst trả kết quả; hosted không tự được gọi. |
| Memory | Lưu/truy xuất dữ liệu tổng hợp qua hai phiên và sau restart. `provider: none` không cung cấp chứng cứ semantic retrieval; dreaming/consolidation vẫn tắt. |
| Lịch | Nếu bật opt-in: tạo job thử có timezone rõ ràng, `delivery: none`, kiểm tra receipt và restart/recovery. Không tự tạo job production từ runbook. |
| Kênh và độ bền | Xác minh riêng Telegram/Zalo, inbound/outbound, replay và tác động không trùng; không suy từ liveness. |

`--enable-automation` không thêm toàn bộ `group:automation` và không bật event/stream/script triggers (`cron.triggers.enabled: false`). Flag vẫn cho phép surface scheduler native mà bản OpenClaw cài hỗ trợ. Nó **không tự áp đặt** `allowCommandJobs: false`: `tools.gatewayPolicy` yêu cầu allowlist tên tool cụ thể, không nhận group/plugin wildcard; cần catalog thực tế và action policy đã review để áp dụng mà không vô tình chặn MCP. [Automation configuration](https://docs.openclaw.ai/gateway/config-automation), [gateway tool policy](https://docs.openclaw.ai/gateway/config-tools/tool-policy).

## Các workflow nghiệp vụ sẵn có

Các helper `asana_export.py`, `briefing.py`, `reviews.py`, `business_inputs.py`, `operations_watch.py` có hợp đồng và giới hạn riêng trong [runbook](runbook.md). Chúng phụ thuộc adapter/state riêng; không tự trở thành tool trong candidate chỉ vì registry đã được nhập. Asana export có giới hạn workspace/phân trang; briefing phải giữ `partial`/`unknown`, telemetry QuickBooks không phải sổ giao dịch đã đối soát, snapshot inventory không đại diện các kho chưa đọc. Không đưa dữ liệu riêng sang hosted mặc định.

Các tuyên bố “đã đọc account thật”, “cron thật đã chạy”, “browser đã đạt” trong phần nghiệm thu cũ của nhánh V2 là ghi chép của lần chạy trước. Đợt sửa này chưa tái xác minh các bằng chứng đó trên máy thật. Test trong repo dùng dữ liệu tổng hợp và loopback giả lập; kết quả CI/Linux không chứng nhận account production, ACL trên máy người dùng, hoặc nguyên nhân Gateway từng tắt bất thường.
