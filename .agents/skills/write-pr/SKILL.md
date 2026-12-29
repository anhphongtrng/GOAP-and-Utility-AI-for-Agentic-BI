---
name: write-pr
description: >-
  Viết mô tả pull request cho dự án Agentic BI (repo anhphongtrng/GOAP-and-Utility-AI-for-Agentic-BI)
  theo đúng .github/PULL_REQUEST_TEMPLATE.md và tạo PR (qua gh CLI nếu đã cài, hoặc xuất bản nháp kèm
  link mở PR trên GitHub). Dùng bất cứ khi nào người dùng nhắc tới PR — "tạo PR", "mở PR", "viết mô tả PR",
  "pull request", "mẫu pr", "PR này mô tả thế nào", hoặc sau khi hoàn tất một nhánh tính năng — kể cả khi
  họ không nói rõ template. Không dùng cho việc chỉ viết commit message (theo Conventional Commits).
---

# Viết PR cho Agentic BI (`GOAP-and-Utility-AI-for-Agentic-BI`)

- **Repo:** `anhphongtrng/GOAP-and-Utility-AI-for-Agentic-BI`
- **Ngôn ngữ PR:** Tiếng Việt; **tiêu đề PR** theo chuẩn Conventional Commits (`type(scope): des`).
- **Quy ước nội dung dự án:** Tập trung vào phạm vi **Agentic BI** (không nhắc base code mẫu AI20K trừ khi đang dọn bỏ nó); **không ghi mốc "Tuần X"** vào tiêu đề hay mô tả PR chính thức.

## Trước khi viết

1. Đọc `.github/PULL_REQUEST_TEMPLATE.md` — đây là nguồn chân lý của cấu trúc PR; nếu template thay đổi thì PR phải theo bản mới, đừng chép lại từ ký ức.
2. Đọc `.github/workflows/ci.yml` để nắm chính xác các bước CI bắt buộc đang bật (`ruff check`, `ruff format --check`, `mypy`, `pytest -m "not live_llm"`, `gitleaks`, `pip-audit`).
3. Xem thay đổi thật trên git, tuyệt đối không đoán (trên Windows PowerShell dùng `;` thay cho `&&`):
   ```powershell
   git branch --show-current
   git log --oneline develop..HEAD
   git diff --stat develop...HEAD
   ```
   - **Base mặc định:** `develop` cho mọi nhánh tính năng/sửa lỗi (`feat/*`, `fix/*`, `chore/*`, `docs/*`).
   - Chỉ chọn base `main` khi mở PR phát hành/đóng mốc từ nhánh `develop` → `main`.
   - Nếu `gh` CLI đã cài, có thể kiểm tra lại thực tế gần nhất bằng `gh pr list --state merged -L 3 --json baseRefName`.
4. Kiểm tra rò rỉ thông tin nhạy cảm & file local trước khi soạn PR:
   - Xác nhận diff **không chứa** API key, token, mật khẩu thật (kể cả trong `.env.example`, `alembic.ini`, comment hay tài liệu).
   - Xác nhận **không dính** các file nội bộ local như `.env`, `docs/checklist-6-weeks.local.md`, `.agents/rules/local-workflow.md`.
   - Nếu phát hiện dấu hiệu lộ secret, dừng lại và cảnh báo người dùng ngay; đã lộ thì phải **rotate key** theo `SECURITY.md`, xóa commit là chưa đủ.

## Viết body

Giữ nguyên đúng các mục của `.github/PULL_REQUEST_TEMPLATE.md`, xóa comment HTML hướng dẫn khi điền. Viết ngắn gọn, tập trung vào **hành vi thay đổi** và **bằng chứng kiểm chứng** — người review đã có tab `Files changed`, PR chỉ cần giúp họ định vị nhanh.

### 1. `## Thay đổi gì`
- Mô tả thay đổi theo **hành vi / luồng xử lý**, không liệt kê dài dòng từng file.
- Khi thay đổi kiến trúc luồng dữ liệu, schema DB hoặc UI, chèn sơ đồ ASCII ngắn (vd `SemanticQuery → Validator → SQLGenerator → Engine → Formatter`) để hiểu nhanh hơn văn xuôi.
- Ghi rõ phần **chưa triển khai / tạm hoãn** nếu có (ví dụ: integration test trên PostgreSQL thật tạm `skip` khi chưa bật Docker Desktop, hoặc chưa đụng base code AI20K).

### 2. `## Loại thay đổi`
- Tick đúng **một ô** phù hợp nhất với PR (`fix`, `feat`, `docs`, `chore / refactor / test`).
- Lưu ý: mục `docs` trong template gốc dành riêng cho `docs/guide/**` (Technical Book của template cũ). Dự án Agentic BI thường **không đụng `docs/guide/**`** — các thay đổi spec/tài liệu dự án ở `docs/specs/**` hoặc `docs/*.md` nên chọn `chore / refactor / test` (hoặc `docs` kèm ghi rõ không thuộc `docs/guide/**`).

### 3. `## Checklist`
**Chỉ tick `[x]` khi lệnh đó đã thực sự chạy và xanh trong phiên làm việc hiện tại.** Không bao giờ tick khống:
- **Lint & Format (`ruff`):** Dự án **có cấu hình `ruff.toml`** và CI bắt buộc cả 2 lệnh:
  ```powershell
  .venv\Scripts\ruff.exe check src/ tests/
  .venv\Scripts\ruff.exe format --check src/ tests/
  ```
- **Type check (`mypy`):** Dự án **có cấu hình `mypy.ini`** và CI bắt buộc chạy `.venv\Scripts\mypy.exe`. Ghi rõ kết quả `mypy` cùng dòng kiểm tra chất lượng code (hoặc ở mục `Kiểm chứng`).
- **Kiểm thử (`pytest`):** Lệnh chuẩn khớp CI (chạy với Mock LLM, không tốn chi phí API):
  ```powershell
  $env:APP_ENV="test"; $env:OPENAI_API_KEY="test-key"; .venv\Scripts\pytest.exe tests/ -v -m "not live_llm"
  ```
  - Khi chạy cục bộ riêng cho phần Agentic BI (hoặc khi chưa bật Docker PostgreSQL), ghi trung thực phạm vi đã chạy và số ca `passed` / `skipped` (vd: `tests/unit/ tests/integration/: 71 passed, 4 skipped do chưa bật Docker Postgres`).
  - Nếu có thay đổi Alembic migration hoặc Data Generator, nêu thêm kết quả offline preview (`alembic upgrade head --sql`, `python -m src.database.seed --profile benchmark --seed 42 --dry-run`).
- **Bảo mật & Secrets:** Chỉ tick sau khi đã tự rà soát `git diff` xác nhận không có secret/credential thật, không có `.env` hay file local.
- **Mục `docs/guide/**`:** Nếu không sửa thư mục này, để `[ ]` kèm ghi chú *(không đụng `docs/guide/**`)* — tuyệt đối không tick khống.

## Khung body mẫu

```markdown
## Thay đổi gì

<Mô tả ngắn gọn theo hành vi + sơ đồ luồng ASCII nếu hữu ích; ghi rõ phạm vi không đổi và phần chờ bước sau (nếu có)>

## Loại thay đổi

- [ ] `fix` — sửa lỗi
- [x] `feat` — tính năng mới
- [ ] `docs` — **nội dung Technical Book** (`docs/guide/**`) → cần review của @AI20K-Build-Phase/book-maintainers
- [ ] `chore` / `refactor` / `test`

## Checklist

- [x] `ruff check .` sạch — đã chạy `ruff check src/ tests/`, `ruff format --check src/ tests/` và `mypy` xanh 100%
- [x] `pytest` xanh — `<ghi rõ lệnh & kết quả thực tế, vd: tests/unit/ tests/integration/: 71 passed, 4 skipped (chưa bật Docker)>`
- [x] **Không có API key / token / credential** trong diff (kể cả `.env.example`, `alembic.ini`)
- [ ] Nếu đụng `docs/guide/**`: đã kiểm tra nội dung hiển thị đúng và link không chết *(không đụng `docs/guide/**`)*

## Kiểm chứng

- `<lệnh 1>`: `<kết quả thực tế>`
- `<lệnh 2>`: `<kết quả thực tế>`
```

## Tạo PR (Quy trình an toàn trên Windows)

1. **Tôn trọng quyền kiểm soát push của người dùng:**
   - **Không bao giờ tự `git push`** nếu người dùng mới chỉ yêu cầu *viết nháp mô tả PR*. Trình bày tiêu đề + body trong hội thoại để người dùng duyệt trước.
   - Chỉ `git push -u origin <branch>` và tạo PR khi người dùng yêu cầu rõ *"mở PR"* / *"tạo PR"*.
2. **Kiểm tra `gh` CLI trên máy (`Get-Command gh -ErrorAction SilentlyContinue`):**
   - **Nếu đã cài `gh` và đã đăng nhập (`gh auth status`):**
     Ghi body chuẩn UTF-8 ra file tạm trong thư mục scratch (tránh lỗi ký tự tiếng Việt/backtick trong PowerShell và không dùng `/tmp/` của Linux), rồi chạy:
     ```powershell
     gh pr create --base develop --head <branch> --title "<type>(<scope>): <mô tả ngắn>" --body-file "<đường_dẫn_file_tạm>"
     ```
   - **Nếu chưa cài `gh` CLI:**
     Cung cấp ngay cho người dùng:
     1. **Tiêu đề PR** (copy 1 dòng).
     2. **Toàn bộ nội dung Markdown của body** trong code block để copy thẳng vào GitHub.
     3. **Link mở nhanh PR trên GitHub:**
        `https://github.com/anhphongtrng/GOAP-and-Utility-AI-for-Agentic-BI/compare/develop...<branch>?expand=1`

## Bẫy thường gặp

- **Tick checklist khống** — người review và chính bạn dựa vào đó; chỉ tick khi có lệnh và kết quả thực tế trong phiên này.
- **Quên `ruff format --check` và `mypy`** — dù template PR chỉ nhắc `ruff check .`, file `.github/workflows/ci.yml` của dự án này chạy cả `ruff format --check src/ tests/` lẫn `mypy`, nên luôn kiểm tra cả 3 trước khi mở PR để tránh đỏ CI.
- **Nhầm base `main` thay vì `develop`** — các nhánh `feat/*`, `fix/*` phải mở PR vào `develop`.
- **Dùng cú pháp Linux (`&&`, `/tmp/pr-body.md`) trên Windows PowerShell 5.1** — dùng `;` kiểm tra `$LASTEXITCODE` và ghi file tạm vào thư mục scratch hoặc xuất trực tiếp ra hội thoại nếu chưa cài `gh`.
- **Mô tả kiểu liệt kê file-by-file hoặc ghi "Tuần X"** — mô tả theo hành vi + bằng chứng kiểm chứng, không sao chép `git diff --stat` và không ghi mốc tuần vào PR chính thức.
- **Lọt secrets hoặc file local** — kiểm tra kỹ không có key thật, `.env` hay `docs/checklist-6-weeks.local.md`.
