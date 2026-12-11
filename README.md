# Mi Core on OpenClaw

Mã Mi Javis 2.0 để audit trợ lý vận hành chạy trên OpenClaw: cấu hình candidate riêng, cầu nối MCP, agent điều phối, bộ đọc nguồn nghiệp vụ và các adapter dự án. Bản đang chạy trên máy, một số adapter và dữ liệu vận hành vẫn thuộc môi trường riêng.

| Thành phần | Vai trò |
| --- | --- |
| [`src/bridge.py`](src/bridge.py) | MCP stdio giới hạn phạm vi cho kết nối đã có, tìm lịch sử, workflow mẫu và đọc Excel mẫu |
| [`src/mcp_protocol.py`](src/mcp_protocol.py) | JSON-RPC và vòng đời MCP stdio theo tập chức năng đã công bố |
| [`src/runtime_info.py`](src/runtime_info.py) | Phiên bản và dấu vân tay nguồn của process đang trả lời, không đọc tài khoản riêng |
| [`src/candidate.py`](src/candidate.py), [`src/candidate_health.py`](src/candidate_health.py) | Tạo profile thử riêng, cấu hình agent/MCP/lịch theo opt-in và kiểm tra readiness |
| [`src/asana_export.py`](src/asana_export.py), [`src/briefing.py`](src/briefing.py), [`src/operations_watch.py`](src/operations_watch.py) | Đọc task được cấp quyền, xử lý deadline và theo dõi tình trạng cập nhật nguồn |
| [`src/business_inputs.py`](src/business_inputs.py), [`src/reviews.py`](src/reviews.py) | Đọc nguồn nghiệp vụ đã giới hạn và kiểm tra chứng cứ trước khi tổng hợp |
| [`src/raw_job.py`](src/raw_job.py) | Một adapter dự án nội dung; không đại diện cho toàn bộ Mi |
| [`scripts/start-ollama.ps1`](scripts/start-ollama.ps1) | Khởi động Ollama trên IPv4 loopback bằng đường dẫn mô hình do operator cung cấp |
| [`docs/architecture.md`](docs/architecture.md) | Luồng dữ liệu, ranh giới tin cậy và các điểm cần audit |
| [`docs/runbook.md`](docs/runbook.md) | Cách kiểm tra, cấu hình cục bộ và tiêu chí nghiệm thu |
| [`templates/`](templates/) | Mẫu chính sách agent và sổ bàn giao, không chứa dữ liệu thật |
| [`tests/`](tests/) | Kiểm thử hồi quy offline bằng dữ liệu tổng hợp |
| [`docs/acceptance.md`](docs/acceptance.md) | Tiêu chí nghiệm thu bản vận hành đầy đủ và bằng chứng còn cần |
| [`docs/audit-2026-12-11.md`](docs/audit-2026-12-11.md) | Phạm vi audit nhánh 2.0, các lỗi đã sửa và giới hạn kiểm chứng |

## Xem và kiểm tra offline

```powershell
python -m pip install -r requirements-runtime.txt
python -m compileall -q src tests
python -m unittest discover -s tests -v
python src/bridge.py describe
python src/bridge.py runtime-info
```

Để kiểm tra qua stdio, cần đủ handshake. Ví dụ PowerShell:

```powershell
@'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"mi-offline-audit","version":"1.0.0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"mi_runtime_info","arguments":{}}}
'@ | python src/bridge.py serve
```

Server triển khai tập chức năng đồng bộ MCP **2025-11-25**: initialize, ping,
tools/list và tools/call qua stdio. Nó không công bố hỗ trợ các phiên bản mới
hơn, transport HTTP, MCP Tasks, streaming hoặc hủy một adapter đang bị treo.
Thông điệp đầu vào có giới hạn kích thước và độ sâu; bộ kiểm tra schema chỉ
hỗ trợ các từ khóa được dùng bởi hợp đồng công cụ trong repo, và từ chối từ
khóa chưa triển khai.

Sau khi cài dependency, bộ test cần Python 3.11 trở lên và chạy offline, không cần tài khoản hoặc Mi cũ. `requirements-runtime.txt` cung cấp IANA timezone cho cả Windows. Để dùng kết nối thật, cầu nối cần bộ adapter của bản Mi đã cài và các thư mục riêng được chỉ định trong [runbook](docs/runbook.md). Repo này chưa phải gói cài độc lập hay kết quả chứng nhận vận hành production.

## Phạm vi thực tế

`mi_runtime_info` hoạt động ngay cả khi chưa cài adapter riêng. Nó phân biệt
cấu hình có mặt với kết nối đã xác minh, và ghi rõ khả năng của **cầu nối này**:

- Gmail: kiểm tra OAuth và tìm thư qua adapter đọc; không gửi thư.
- Drive: tìm file theo tên; không tạo hoặc sửa file.
- Asana: đọc task trong project; không tạo hoặc cập nhật task.
- GitHub: đọc metadata repo trong danh sách được cấp.
- Workflow và Excel: chỉ fixture tổng hợp cục bộ đã giới hạn.

Nhánh Mi Javis 2 còn có bộ tạo candidate, watcher và adapter dự án. Xem
[runbook candidate](docs/candidate.md) để kiểm tra các lớp này và bật MCP/lịch
theo cấu hình được cấp. Dữ liệu và adapter riêng của bản Mi đang chạy vẫn
cần được đối chiếu tại runtime. Kết quả offline không chứng minh API, lịch
hoặc kênh vận hành thật đã hoạt động.

Chỉ commit mã và tài liệu đã rà. Token, cấu hình người dùng, snapshot workflow thật, lịch sử, bộ nhớ và dữ liệu Google Review phải nằm ngoài checkout công khai.
