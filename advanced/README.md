# Bài nâng cao (Bonus): MCP Apps và AG-UI

Hai phần bonus đều đọc kết quả của bài chính (`outputs/`, `traces/`) hoặc gọi lại
`solve_case` trong `src/student_agent/workflow.py`. Không phần nào sửa code đã chấm
hay ghi vào `outputs/` và `traces/trace.jsonl`.

## Cài đặt

```bash
python -m pip install -e ".[dev,advanced]"
python -m pytest advanced -q        # 17 test: 11 MCP Apps + 6 AG-UI
```

Chạy hai script chụp màn hình cần thêm `pip install playwright`. Script dùng Microsoft
Edge có sẵn trên máy (`channel="msedge"`), nên không cần `playwright install`.

---

## 1. MCP Apps: màn hình duyệt case (`advanced/mcp_apps/`)

| File | Vai trò |
|---|---|
| `case_review_server.py` | MCP server `case-review`, dùng extension `io.modelcontextprotocol/ui` |
| `review.html` | View (giao diện) chạy trong iframe của host |
| `demo_host.py`, `host.html` | Host tối giản để demo trên trình duyệt (cổng 8765) |
| `test_case_review.py` | Test |
| `capture_demo.py` | Chụp màn hình vào `screenshots/` |

Server có 4 tool:

- **`review_case(case_id)`**
  - Có `_meta.ui.resourceUri = "ui://case-review/review.html"`.
  - Trả về `structuredContent` gồm: kết luận, các dòng hoàn tiền, bên chịu trách nhiệm,
    nguyên nhân, xung đột dữ liệu, timeline từ trace, và danh sách bằng chứng.
  - Mỗi bằng chứng ghi kèm phần nào của kết luận dùng nó. Bằng chứng không được phần nào
    dùng sẽ hiện cảnh báo "unlinked".
- **`flag_case(case_id, reason_code)`**
  - Có `visibility: ["app"]`, nên chỉ View gọi được, model không thấy tool này.
  - Ghi vào `review/flags.jsonl`. Gọi lại với cùng tham số không ghi thêm dòng mới.
- **`list_cases`** và **`list_flagged`**: tool thường.

Resource `ui://case-review/review.html` có MIME `text/html;profile=mcp-app`.

Cách View làm việc với host:

1. Bắt tay với host qua JSON-RPC trên `postMessage`: gửi `ui/initialize`, rồi
   `ui/notifications/initialized`.
2. Nhận kết quả qua `ui/notifications/tool-result`.
3. Gọi `tools/call` khi người duyệt bấm **Flag**.

Về an toàn: View chỉ nhận message từ `window.parent` và chỉ hiển thị bằng `textContent`.
Phía server, `case_id` phải khớp `CASE_ID_PATTERN` của bài chính (`^[A-Z0-9][A-Z0-9_-]{2,63}$`)
và phải có file tương ứng trong `outputs/`, nên `../secrets` bị từ chối.

Chạy:

```bash
python advanced/mcp_apps/case_review_server.py --root .   # stdio, cho host MCP thật
python advanced/mcp_apps/demo_host.py --root .            # mở http://127.0.0.1:8765
python advanced/mcp_apps/capture_demo.py                  # chụp 021, 007, 082
```

> ⚠️ Giả định: đề không bắt buộc host cụ thể, nên tôi tự viết `demo_host.py`, một host tối
> giản chứ không dùng `basic-host` của ext-apps. Host này:
> - nạp View vào iframe `sandbox="allow-scripts"`;
> - chuyển `tools/call` từ View sang server qua `mcp.Client` chạy cùng tiến trình;
> - chặn View gọi tool không có `"app"` trong `visibility`.

Ảnh chụp: `screenshots/review_L3A_MOCK_021.png`, `review_L3A_MOCK_007.png` và
`review_L3A_MOCK_082.png`. Ảnh case 082 có thao tác flag `REFUND_AMOUNT_DOUBT`.

---

## 2. AG-UI: xem điều tra trực tiếp và hỏi tiếp (`advanced/ag_ui/`)

| File | Vai trò |
|---|---|
| `investigation.py` | Bọc gateway và trace để phát sự kiện AG-UI; chứa bộ trả lời câu hỏi tiếp theo |
| `server.py` | Endpoint `POST /agent` (SSE, `RunAgentInput`); trang `/`; `/cases` (cổng 8766) |
| `app.html` | Giao diện hai cột: timeline và tool call bên trái, chat bên phải |
| `test_ag_ui.py` | Test |
| `capture_demo.py` | Chụp màn hình vào `screenshots/` |

Có hai loại lượt chạy.

**Lượt điều tra** (`forwardedProps = {"action": "investigate", "case_id": ...}`) chạy
`solve_case` thật. Server phát các sự kiện sau:

- **Mở đầu:** `RUN_STARTED`, rồi `STATE_SNAPSHOT`.
- **Mỗi agent:** `STEP_STARTED` và `STEP_FINISHED`, sinh từ `task_assigned` và `handoff`
  của trace.
- **Mỗi lời gọi tool:** `TOOL_CALL_START`, `TOOL_CALL_ARGS`, `TOOL_CALL_END`, rồi
  `TOOL_CALL_RESULT`.
  - `TOOL_CALL_RESULT` chỉ chứa tóm tắt: số lần thử, số lần retry, `evidence_ref`.
  - Không gửi dữ liệu thô của khách.
- **Mỗi sự kiện trace:** `STATE_DELTA` dạng JSON Patch, thêm vào `/timeline/-`.
- **Kết thúc thành công:** `STATE_DELTA` gán `/output`, đặt `/status` thành `done`, sau đó là
  tin nhắn tóm tắt (`TEXT_MESSAGE_*`) và `RUN_FINISHED`.
- **Khi lỗi** (case không tồn tại, solver ném exception): `RUN_ERROR`, và không gửi gì sau đó.

**Lượt hỏi tiếp** trong cùng `threadId` trả lời dựa trên output đã có:

- hoàn bao nhiêu;
- ai chịu trách nhiệm;
- bằng chứng nào;
- có xung đột dữ liệu không;
- vì sao.

Bộ trả lời viết theo luật, không gọi LLM. Hỏi ở thread khác thì nhận câu "chưa có kết quả".

Chạy:

```bash
day24 mock-server --fault-rate 0.05               # terminal 1, có lỗi 503 để thấy retry
python advanced/ag_ui/server.py --root .          # terminal 2, mở http://127.0.0.1:8766
python advanced/ag_ui/capture_demo.py             # tự bật cả hai, chụp màn hình
```

Server AG-UI ghi trace riêng vào `traces/agui-trace.jsonl`, không đụng `traces/trace.jsonl`
(file mà `day24 package` đóng gói).

Ảnh chụp: `screenshots/agui_timeline_chat.png`. Ảnh chụp case L3A_MOCK_015 với
`fault-rate 0.05`: `get_order` hiện badge "retry ×1 ok", trạng thái done, và ba câu hỏi
tiếp đều được trả lời.
