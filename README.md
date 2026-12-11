# Mi Core on OpenClaw

Bản mã khởi đầu để audit cấu trúc trợ lý vận hành chạy trên OpenClaw. Repo chứa cầu nối MCP, script chạy Ollama cục bộ, hướng dẫn và mẫu chính sách. Bản đang chạy trên máy và dữ liệu vận hành vẫn thuộc môi trường riêng.

| Thành phần | Vai trò |
| --- | --- |
| [`src/bridge.py`](src/bridge.py) | MCP stdio giới hạn phạm vi cho kết nối đã có, tìm lịch sử, workflow mẫu và đọc Excel mẫu |
| [`src/raw_job.py`](src/raw_job.py) | Điều phối bản nháp RAW, QA và lịch. Xem [kết quả audit sandbox](docs/raw-sandbox-audit.md). |
| [`src/candidate.py`](src/candidate.py) | Tạo state riêng cho Gateway native, điều phối agent, memory và tuyến model tách biệt |
| [`src/asana_export.py`](src/asana_export.py), [`src/briefing.py`](src/briefing.py) | Đọc Asana được cấp quyền và tổng hợp deadline có nguồn cho lịch native |
| [`src/reviews.py`](src/reviews.py), [`src/candidate_health.py`](src/candidate_health.py) | Đọc lại một review trước khi soạn nháp, và kiểm tra sức khỏe có giới hạn retry |
| [`scripts/start-ollama.ps1`](scripts/start-ollama.ps1) | Khởi động Ollama trên IPv4 loopback bằng đường dẫn mô hình do operator cung cấp |
| [`docs/architecture.md`](docs/architecture.md) | Luồng dữ liệu, ranh giới tin cậy và các điểm cần audit |
| [`docs/runbook.md`](docs/runbook.md) | Cách kiểm tra, cấu hình cục bộ và tiêu chí nghiệm thu |
| [`templates/`](templates/) | Mẫu chính sách agent và sổ bàn giao, không chứa dữ liệu thật |

## Xem và kiểm tra offline

```powershell
python -m py_compile src/bridge.py
python src/bridge.py describe
'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python src/bridge.py serve
```

Chế độ offline cần Python 3.11 trở lên, không cần tài khoản, mạng hoặc Mi cũ. Để dùng kết nối thật, cầu nối cần bộ adapter của bản Mi đã cài và các thư mục riêng được chỉ định trong [runbook](docs/runbook.md). Repo này là điểm xuất phát để audit, chưa phải gói cài độc lập hay kết quả chứng nhận vận hành production.

Chỉ commit mã và tài liệu đã rà. Token, cấu hình người dùng, snapshot workflow thật, lịch sử, bộ nhớ và dữ liệu Google Review phải nằm ngoài checkout công khai.

Bắt đầu nhánh thử theo [runbook candidate](docs/candidate.md).
