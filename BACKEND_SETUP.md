# Hướng dẫn Cài đặt & Khởi chạy Hệ thống PoseXimi (Fullstack + AI Pipeline)

Tài liệu này hướng dẫn chi tiết cách thiết lập cơ sở dữ liệu, cấu hình biến môi trường, khởi chạy dịch vụ **Node.js (Web + Auth + Reverse Proxy)** cùng **Python FastAPI (AI Pose Pipeline)** và kiểm thử toàn bộ luồng hoạt động của dự án **PoseXimi**.

---

## 1. Kiến trúc tổng quan

Hệ thống gồm 4 thành phần chính phối hợp với nhau:

```text
[Trình duyệt / PWA]
        │  HTTP (Port 5500)
        ▼
[Node.js Server - backend/server.mjs]
   ├── Static Frontend (index.html, js/, css/, assets/)
   ├── Auth & User Storage API (/api/auth/*, /api/images/*)
   └── AI Reverse Proxy (/api/v1/*) ──► [Python FastAPI AI - Port 8001]
                                              │  (backend/ai/pose_pipeline_plugin.py)
                                              ├──► [PostgreSQL + pgvector - Port 5432]
                                              └──► [AI Model Router - Port 8000]
                                                     ├── d1-omni-2b (System-1 Validate & Similarity)
                                                     ├── qwen-3.5-9b-vision (VLM Scene Analysis)
                                                     ├── bge-m3 & bge-reranker-v2-m3 (RAG & Rerank)
                                                     └── Image Edit Engine (/v1/images/edits)
```

---

## 2. Yêu cầu hệ thống (Prerequisites)

Trước khi bắt đầu, hãy đảm bảo máy chủ/máy cá nhân đã cài đặt:

1. **Node.js**: Phiên bản `>= 18.x` (khuyến nghị `20 LTS`) đi kèm `npm`.
2. **Python**: Phiên bản `>= 3.10` đi kèm `pip` và `venv`.
3. **PostgreSQL**: Phiên bản `>= 15` đã cài đặt extension **`pgvector`**.
4. **AI Model Router**: Dịch vụ inference đang chạy (mặc định tại `http://127.0.0.1:8000`) và phục vụ đầy đủ các model:
   - `d1-omni-2b` (endpoint `/v1/systemone`)
   - `qwen-3.5-9b-vision` (endpoint `/v1/chat/completions`)
   - `bge-m3` (endpoint `/v1/embeddings`)
   - `bge-reranker-v2-m3` (endpoint `/v1/rerank`)
   - Model chỉnh sửa/ghép ảnh (endpoint `/v1/images/edits`)

---

## 3. Cấu hình biến môi trường (`.env`)

Sao chép file mẫu `.env.example` thành `.env` tại thư mục gốc dự án (`tdtt-project-main/`):

```bash
cp .env.example .env
```

Mở file `.env` và cập nhật các thông số phù hợp với môi trường của bạn:

```env
# --- Cấu hình Web & Node.js Server ---
PORT=5500
APP_ORIGIN=http://localhost:5500
AI_BACKEND_URL=http://127.0.0.1:8001

# --- Cấu hình Cơ sở dữ liệu PostgreSQL ---
DATABASE_URL=postgresql://poseximi:poseximi@127.0.0.1:5432/poseximi
DB_DSN=postgresql://poseximi:poseximi@127.0.0.1:5432/poseximi
DB_POOL_MIN_SIZE=1
DB_POOL_MAX_SIZE=10

# --- Bảo mật & Gửi Email xác thực (Auth) ---
OTP_SECRET=change-this-to-a-long-random-secret
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-email@gmail.com
SMTP_PASS=your-app-password
MAIL_FROM="PoseXimi <your-email@gmail.com>"

# --- Cấu hình AI Pipeline (Python FastAPI) ---
ROUTER_URL=http://127.0.0.1:8000
SYS1_MODEL=d1-omni-2b
VLM_MODEL=qwen-3.5-9b-vision
EMBED_MODEL=bge-m3
RERANK_MODEL=bge-reranker-v2-m3
POSE_TOP_K=5
SIMILARITY_PASS_THRESHOLD=70.0
REWARM_AFTER_GEN=true
```

> **Lưu ý:** Nếu đặt `SMTP_HOST` trống hoặc ở chế độ dev, kiểm tra console của Node.js server để xem log mã OTP xác thực khi đăng ký tài khoản mới.

---

## 4. Thiết lập Cơ sở dữ liệu (PostgreSQL + pgvector)

### 4.1. Tạo Database và kích hoạt `pgvector`

Đăng nhập vào PostgreSQL (`psql -U postgres`) và chạy các lệnh sau:

```sql
CREATE USER poseximi WITH PASSWORD 'poseximi';
CREATE DATABASE poseximi OWNER poseximi;
\c poseximi
CREATE EXTENSION IF NOT EXISTS vector;
```

### 4.2. Chạy Migration cho hệ thống người dùng (Auth & Sessions)

Chạy script migration có sẵn để tạo các bảng `users`, `user_images`, `user_sessions`, `password_reset_tokens`, `email_verification_codes`:

```bash
node backend/migrate.mjs
```

### 4.3. Kiểm tra bảng dữ liệu mẫu tư thế (`pose_templates`)

Pipeline AI Stage 1 truy vấn bảng `pose_templates` trong PostgreSQL. Hãy đảm bảo bảng này đã được tạo và nạp dữ liệu vector embedding từ kho dữ liệu pose của bạn với các cột chính:
- `filename` (`TEXT`)
- `image_path` (`TEXT` — đường dẫn tuyệt đối hoặc tương đối hợp lệ tới file ảnh pose trên đĩa)
- `raw_json` (`JSONB` — chứa `shot`, `angle`, `support`, `prop`, `poses`, `group_prompt`, `tags`)
- `valid` (`BOOLEAN`)
- `count` (`INTEGER` — số người trong khung hình, từ $1$ đến $4$)
- `support` (`TEXT` — `lying`, `seated`, `leaning`, `airborne`, `ground`)
- `prop` (`TEXT`, nullable)
- `embedding` (`VECTOR` — vector đầu ra từ `bge-m3`)

---

## 5. Cài đặt thư viện (Dependencies)

### 5.1. Cài đặt gói Node.js

Tại thư mục gốc `tdtt-project-main/`:

```bash
npm install
```

### 5.2. Tạo môi trường ảo và cài đặt gói Python

```bash
# Tạo virtual environment
python3 -m venv .venv

# Kích hoạt virtual environment
# Trên Linux / macOS:
source .venv/bin/activate
# Trên Windows (PowerShell):
# .venv\Scripts\Activate.ps1

# Cài đặt các thư viện FastAPI, httpx, psycopg, pgvector, Pillow
pip install -r backend/ai/requirements.txt
```

---

## 6. Khởi chạy hệ thống

Để hệ thống hoạt động đầy đủ, bạn cần chạy song song **2 tiến trình** (mở 2 cửa sổ Terminal tại thư mục `tdtt-project-main/`):

### Terminal 1: Khởi chạy Python FastAPI AI Backend (Cổng `8001`)

```bash
# Đảm bảo đã kích hoạt .venv
source .venv/bin/activate

# Chạy qua npm script
npm run start:ai
```

*(Hoặc chạy trực tiếp bằng uvicorn: `uvicorn backend.ai.pose_pipeline_plugin:app --host 0.0.0.0 --port 8001`)*

Khi khởi động thành công, service sẽ tự động kết nối pool PostgreSQL và pre-warm 2 model `d1-omni-2b` cùng `qwen-3.5-9b-vision` trên Model Router.

### Terminal 2: Khởi chạy Node.js Web + Auth + AI Proxy (Cổng `5500`)

```bash
npm start
```

Mở trình duyệt và truy cập: **`http://localhost:5500`**

---

## 7. Kiểm tra Health Check & Chạy Test

### 7.1. Kiểm tra kết nối giữa Node.js Proxy và Python AI

```bash
curl http://localhost:5500/api/v1/health
```

Kết quả trả về hợp lệ sẽ hiển thị trạng thái `ok` cùng danh sách model đang cấu hình (`d1-omni-2b`, `qwen-3.5-9b-vision`, `bge-m3`, `bge-reranker-v2-m3`).

### 7.2. Chạy bộ kiểm thử tự động

Dự án đi kèm các bộ test tích hợp (sử dụng Node built-in test runner):

```bash
# Kiểm thử tích hợp AI Proxy & luồng Stage 1 -> Stage 2 -> Stage 3
npm run test:ai

# Kiểm thử xác thực người dùng (Auth / OTP / Sessions)
node tests/backend-auth.test.mjs

# Kiểm thử render giao diện cơ bản
node tests/render-smoke.mjs
```

---

## 8. Luồng sử dụng 3 giai đoạn trên giao diện

1. **Stage 1 — Phân tích & Gợi ý tư thế (`POST /api/v1/pose-candidates`)**:
   - Người dùng tải lên **Ảnh bối cảnh (Background)** và **Ảnh mẫu/nhóm (Subject)** tại bước tạo phiên chụp.
   - Hệ thống kiểm tra chất lượng ảnh bằng `d1-omni-2b`, phân tích không gian bằng `qwen-3.5-9b-vision`, tìm kiếm vector trong `pgvector` và xếp hạng lại bằng `bge-reranker-v2-m3`.
2. **Stage 2 — Ghép ảnh xem trước (`POST /api/v1/preview`)**:
   - Người dùng chọn một tư thế gợi ý và bấm **Thử xem trước với ảnh của tôi**.
   - Hệ thống tạo ảnh ghép composite giữ nguyên bối cảnh + trang phục/khuôn mặt người dùng theo dáng đã chọn, đồng thời hiển thị ảnh tham chiếu thu nhỏ trên màn hình Camera.
3. **Stage 3 — Chấm điểm tương đồng sau khi chụp (`POST /api/v1/similarity`)**:
   - Sau khi bấm chụp ảnh trên giao diện Camera, hệ thống đối chiếu ảnh thực tế với ảnh mẫu/ảnh ghép AI và trả về điểm tổng hợp ($0\text{--}100\%$) cùng 4 chỉ số chi tiết (tư thế & tay chân, góc máy & bố cục, bối cảnh & ánh sáng, tổng thể).

---

## 9. Xử lý sự cố thường gặp (Troubleshooting)

| Hiện tượng / Mã lỗi | Nguyên nhân | Cách khắc phục |
| :--- | :--- | :--- |
| **`502 Bad Gateway`** khi gọi `/api/v1/*` | Server Python FastAPI (`:8001`) chưa chạy hoặc sai biến `AI_BACKEND_URL`. | Kiểm tra Terminal 1 xem `uvicorn` đã chạy trên cổng `8001` chưa và đối chiếu `AI_BACKEND_URL` trong `.env`. |
| **`422 Input images failed System-1 quality gate`** | Ảnh tải lên quá mờ, tối, bị hỏng hoặc model `d1-omni-2b` trên Router chưa sẵn sàng. | Thử lại với ảnh rõ nét, đủ sáng hơn; kiểm tra log của Model Router (`:8000`). |
| **`404 No matching pose templates found in database`** | Bảng `pose_templates` chưa có dữ liệu hoặc cột `valid` không có bản ghi `TRUE`. | Nạp dữ liệu vào bảng `pose_templates` và kiểm tra cột `valid = TRUE`, `count` từ $1$ đến $4$. |
| Lỗi **`type "vector" does not exist`** | PostgreSQL chưa kích hoạt extension `pgvector`. | Chạy lệnh SQL `CREATE EXTENSION IF NOT EXISTS vector;` trong database `poseximi`. |
| Giao diện tự động dùng **Pose mẫu cục bộ** thay vì AI | Dịch vụ AI Backend (`:8001`) hoặc Model Router (`:8000`) đang offline. | Bật cả 2 dịch vụ backend; frontend có cơ chế tự động fallback để không làm gián đoạn trải nghiệm người dùng. |