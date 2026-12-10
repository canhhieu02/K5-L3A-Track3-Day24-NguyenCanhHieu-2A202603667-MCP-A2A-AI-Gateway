# Architecture Record · Day 24 · Track 3

Tác giả: Nguyễn Cảnh Hiếu (2A202603667). Code: `src/student_agent/workflow.py`
(`workflow_sha` 2fc8681fefa0 cho các lần chạy thí nghiệm và lần chạy `final`).
Tài liệu chỉ mô tả quyết định kiểm chứng được, không chứa prompt hay chain-of-thought.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── classify_claim(customer_message): luật regex, không LLM
   │  task_assigned (decision_code = việc giao)
   ├─► order-agent     get_order, get_order_items
   ├─► payment-agent   get_payments
   ├─► refund-agent    get_refunds
   ├─► shipment-agent  get_shipment
   └─► policy-agent    get_policy(topic)  (+ policy_decided)
          │ mọi lời gọi: CaseContext.fetch → ResilientGateway.try_call → MCP server
          │ mỗi evidence được dùng: tool_result_consumed (actor = agent, evidence_refs = [ref])
          ▼ handoff (decision_code = kết quả tóm tắt)
Coordinator ── luật nghiệp vụ (decide_*) → Decision → build_output()
   ▼
Verifier ── 7 invariant, PASS hoặc hạ cấp → verification_completed
   ▼  (CLI kiểm schema, ghi outputs/<case_id>.json, case_finalized)
outputs/ + traces/trace.jsonl + results/runs.csv → day24 package → submission.zip
```

Thứ tự điều phối trong `coordinate()`:

1. Không có `referenced_order_ids` → `insufficient_evidence`.
2. order-agent gọi `get_order`. `found=false` → `insufficient_evidence`, trích đúng ref đó.
3. `order_status ∈ {canceled, unavailable}` hoặc lời khách hỏi về refund → refund-agent.
   Có bản ghi refund → `decide_refund` (pending/failed); không có → `decide_paid_but_not_delivered`.
4. Lời khách về thanh toán → `decide_payment` (duplicate → mismatch → split → unsupported).
5. Lời khách về giao trễ / không nhận hàng → `decide_delivery`.
6. Lời khách chung chung → thử thanh toán trước, không thấy bất thường thì kiểm giao hàng.

Lời khách chỉ quyết định **hỏi ai**; kết luận luôn tính từ evidence và nội dung `get_policy`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (input JSON) | Phân loại lời khách bằng regex, giao việc, áp luật nghiệp vụ, ghép output | `task_assigned` cho từng agent; `Decision` → output nháp |
| Order/item | `order_id` | Đơn có tồn tại không, trạng thái, item, seller, `shipping_limit_date`, giá + freight | `handoff` `ORDER_FOUND` / `ORDER_NOT_FOUND` / `ITEMS_<n>` |
| Payment | `order_id` | Danh sách capture, `authorization_id`, tổng đã trả | `handoff` `CAPTURES_<n>` |
| Refund | `order_id` | Bản ghi refund, trạng thái, `expected_by`, `failure_reason` | `handoff` `REFUNDS_<n>` |
| Shipment | `order_id` | `handed_to_carrier_at`, `delivered_at`, `carrier_id`, trạng thái | `handoff` `SHIPMENT_<STATUS>` / `SHIPMENT_NONE` |
| Policy | `topic` | Lấy luật `refund`, `payments`, `late_delivery`, `refund_sla`, `data_sources` | `policy_decided` `APPLY_<TOPIC>` + `handoff` `POLICY_<TOPIC>_LOADED` |
| Verifier | Output nháp + danh sách ref đã nhận trong case | Kiểm 7 invariant (mục 6), hạ cấp nếu sai | `verification_completed` `PASS` hoặc mã lỗi đầu tiên |

Quyền gọi tool (mỗi agent chỉ gọi tool trong miền của mình):

| Tool | Agent duy nhất được gọi |
| --- | --- |
| `get_order`, `get_order_items` | order-agent |
| `get_payments` | payment-agent |
| `get_refunds` | refund-agent |
| `get_shipment` | shipment-agent |
| `get_policy` | policy-agent |
| `get_seller`, `get_customer`, `get_product` | không agent nào gọi: không luật nào cần |

Coordinator và verifier không gọi tool nào.

## 3. Giao tiếp giữa các agent

- **Envelope:** mỗi agent là một hàm `async` nhận `CaseContext` (chứa `case`, `gateway`,
  `trace`, danh sách ref đã nhận) và id cần tra. Agent trả lại evidence envelope nguyên vẹn
  (`evidence_ref`, `domain`, `data`) để coordinator tự áp luật.
- **Correlation:** mọi trace event và mọi lời gọi tool đều mang `case_id` của `CaseContext`.
  Mỗi case có một `CaseContext` mới, nên không có trạng thái nào đi chéo giữa các case.
- **Điều kiện handoff:** agent ghi `handoff` ngay sau khi tool trả evidence hợp lệ. Nếu tool
  hỏng hẳn sau retry, agent raise `MissingEvidence` thay vì handoff, và coordinator hạ cấp case.
- **Timeout:** dùng `call_timeout` = 60 s của `RetryPolicy`; workflow không có timeout riêng.
- **Tránh vòng lặp:** luồng là cây quyết định cố định, tối đa khoảng 6 lời gọi tool mỗi case,
  không agent nào giao việc ngược lại. Lời gọi trùng `(case_id, tool, args)` bị
  `ResilientGateway` cache.
- **Trace:** chỉ ghi event quan sát được và `decision_code`; không ghi lời khách, prompt hay
  dữ liệu cá nhân.

## 4. Evidence lifecycle

1. `CaseContext.fetch(agent, tool, **args)` gọi `gateway.try_call(tool, case_id=cid, ...)`.
   `mcp_gateway` đã kiểm response theo `mcp-evidence-response-v1`; response sai contract thì
   thành lỗi `invalid_response`.
2. Có evidence: lưu `evidence_ref` vào `ctx.received` và emit `tool_result_consumed` với
   `actor` là agent đã dùng nó.
3. Luật nghiệp vụ chỉ đưa vào `Decision.refs` những ref thật sự chứng minh kết luận (theo bảng
   "Evidence cần xem" của GUIDE), ví dụ:
   - `duplicate_charge`: payment + items + policy `payments`;
   - `late_delivery_*`: order + shipment + items + policy `late_delivery`, cộng policy
     `data_sources` khi có xung đột;
   - `insufficient_evidence`: chính evidence `found=false`.
4. Evidence không dùng để kết luận (ví dụ `refunds: []` của đơn huỷ) vẫn có
   `tool_result_consumed` nhưng không vào `evidence_refs` của output.
5. Verifier kiểm `evidence_refs ⊆ ctx.received`. Sau mỗi case CLI gọi `forget_case`, nên
   evidence không bao giờ được dùng lại ở case khác.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`). Chuỗi lỗi thật của server: `503 service unavailable, try again` (khớp marker `503`, `unavailable`, `try again` có sẵn) | Hết retry: `try_call` trả `ok=False`, agent raise `MissingEvidence`, case thành `insufficient_evidence` / `needs_investigation`, confidence 0,2, chỉ trích ref đã nhận | `verification_completed` (`PASS`, hoặc `NO_EVIDENCE_CITED` khi chưa nhận ref nào); cause `TOOL_UNAVAILABLE_<TOOL>_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | Server trả `found=false` như evidence bình thường; dùng làm bằng chứng vắng mặt → `insufficient_evidence` | cause `ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Response sai evidence contract | Không | `MissingEvidence` → hạ cấp như trên, không dùng dữ liệu đó | cause `TOOL_UNAVAILABLE_<TOOL>_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: workflow không dùng LLM (`LLM_PROVIDER` để trống, chỉ dùng luật) | Không cần | Không trace prompt |
| Source conflict | Không | policy-agent gọi `get_policy(topic="data_sources")`, chọn nguồn theo luật (hiện tại: shipment thắng order về ngày giao), ghi vào `data_conflicts`, confidence giảm 0,05 | `task_assigned POLICY_DATA_SOURCES`, `policy_decided APPLY_DATA_SOURCES`; `resolution_code` `CARRIER_TRACKING_AUTHORITATIVE` |
| Invalid specialist result | Không | Thiếu trường cần cho luật (không có ngày giao, ngày bàn giao hay `shipping_limit_date`) → `insufficient_evidence` / `needs_investigation`, confidence 0,3. Output nháp vi phạm invariant → verifier hạ cấp `needs_investigation`, confidence ≤ 0,3 | cause `DELIVERY_DATE_UNKNOWN` / `HANDOFF_TIME_UNKNOWN`; `verification_completed` với mã lỗi đầu tiên |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Tôi kiểm thêm bằng một
nguồn giả luôn trả 503: 1 request → 3 server calls, 2 retries, case ra `insufficient_evidence`
0,2 và không có ref nào. Không sửa `TRANSIENT_MARKERS` / `RetryPolicy`.

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

`verifier()` chạy trên mọi output trước khi trả về CLI:

| # | Invariant | Mã khi vi phạm |
| --- | --- | --- |
| 1 | Tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 chữ số) | `REFUND_LINES_SUM_MISMATCH` |
| 2 | `case_status = no_action` thì tiền hoàn = 0 | `NO_ACTION_WITH_REFUND` |
| 3 | `case_status = action_required` thì có ít nhất 1 `resolution_action` | `ACTION_REQUIRED_WITHOUT_ACTION` |
| 4 | Có ít nhất 1 `evidence_ref` | `NO_EVIDENCE_CITED` |
| 5 | Mọi `evidence_ref` nằm trong danh sách ref nhận được **trong case này** (evidence ownership, entity scope) | `REF_NOT_RECEIVED_IN_CASE` |
| 6 | `insufficient_evidence` đi với tiền hoàn 0 và confidence ≤ 0,5 | `INSUFFICIENT_EVIDENCE_NOT_LOW` |
| 7 | Confidence trong [0, 1] | `CONFIDENCE_OUT_OF_RANGE` |

Vi phạm thì **hạ cấp**: `case_status = needs_investigation`, confidence ≤ 0,3; verifier không sửa
số liệu cho đẹp. Các bảo đảm nằm ở bước dựng output:

- `build_output` tính `recommended_refund_brl` từ `refund_lines`, nên invariant 1 đúng ngay từ đầu.
- Entity trong `affected_entities` lấy trực tiếp từ data của evidence, không lấy từ lời khách.
- Seller chịu trách nhiệm luôn có `party_id` nằm trong `seller_ids`.

Kết quả lần chạy `final`: 100/100 `PASS`.

## 7. Reproducibility

- Python 3.12.10, `pip install -e ".[dev]"` theo `pyproject.toml` (`mcp>=2,<3`,
  `jsonschema>=4.25,<5`); không dùng LLM, không có random seed trong workflow (luật xác định).
- Concurrency: CLI chạy tuần tự 100 case; trong một case các agent cũng gọi tuần tự.
- Lỗi tiêm của server dùng `random.Random()` không seed, nên số retry thay đổi giữa các lần chạy.
- Lệnh:

  ```sh
  day24 mock-server [--fault-rate F]      # terminal riêng
  day24 run --note "<điều kiện>"
  day24 validate && day24 package && day24 verify --mssv 2A202603667
  ```

- Tài nguyên: 100 case chạy khoảng 10–30 giây ở `fault=0` (361 lời gọi MCP), khoảng 1,5 phút
  ở `fault=0.2`. Không ghi API key vào tài liệu.
