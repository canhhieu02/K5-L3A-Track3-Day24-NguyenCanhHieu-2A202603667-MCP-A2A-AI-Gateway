# Báo cáo Day 24 · Track 3 · Nguyễn Cảnh Hiếu · 2A202603667

Fork: https://github.com/canhhieu02/K5-L3A-Track3-Day24-NguyenCanhHieu-2A202603667-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `623ca62` (2026-12-10 11:51:20 +07 = 04:51:20Z), trước lần chạy thí nghiệm đầu
tiên `fault=0` lúc 04:52:05Z. Dự đoán bổ sung ở mục 0b: commit `70902b3` (04:54:24Z), trước lần
chạy `fault=0.2 (lan 2)` lúc 04:55:34Z.

Cơ sở tính: lần chạy `dev` cuối (server không lỗi, `workflow_sha` 2fc8681fefa0) có
`requests` = 361 lời gọi logic cho 100 case. `RetryPolicy` mặc định cho tối đa 3 lần thử
(2 retry). Giả định lỗi 503 tiêm độc lập ở mỗi lần gọi với xác suất p. Một lời gọi logic:

- cần retry lần 1 với xác suất p, retry lần 2 với xác suất p², nên kỳ vọng retry ≈ 361 × (p + p²);
- thất bại hẳn (cả 3 lần đều lỗi) với xác suất p³, nên kỳ vọng failures ≈ 361 × p³.

Agent của tôi gọi tool bằng `gateway.try_call` và tự hạ cấp case về `insufficient_evidence`, nên
CLI không ghi fallback: cột `fallback_cases` dự đoán luôn bằng 0, còn số case bị hạ cấp bằng
xấp xỉ số `failures`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm, `server_calls` = `requests` = 361 |
| `fault=0.05` | ≈ 19 (361 × 0,0525) | 0 | Xác suất 3 lần lỗi liên tiếp = 0,05³ = 0,000125, kỳ vọng 0,05 lời gọi hỏng hẳn trên 361, nên gần như chắc chắn 0 failures; `server_calls` ≈ 380 |
| `fault=0.2` | ≈ 87 (361 × 0,24) | 0 (nhưng ≈ 3 case bị agent tự hạ cấp) | 0,2³ = 0,008, kỳ vọng 361 × 0,008 ≈ 2,9 failures; mỗi failure làm 1 case thành `insufficient_evidence` qua `try_call`, không qua fallback của CLI; `server_calls` ≈ 448 |

### 0b. Dự đoán bổ sung (commit trước 2 lần chạy thêm)

Lý do chạy thêm: lần `fault=0.2` đầu ra 0 failures, trong khi kỳ vọng ≈ 2,9. Theo phân phối
Poisson, xác suất ra 0 khi kỳ vọng 2,9 là e^-2,9 ≈ 5,5 %, nên một lần chạy chưa đủ để kết luận
retry "che hết" lỗi ở mức 0,2. Tôi chạy lại `fault=0.2` và thêm `fault=0.4` để thấy rõ ngưỡng
bắt đầu hạ cấp.

| Điều kiện | Dự đoán `retries` | Dự đoán `failures` / case hạ cấp | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|---|
| `fault=0.2 (lan 2)` | ≈ 87 | ≈ 3 / ≈ 3 | 0 | Cùng công thức như trên; 0 failures vẫn có thể xảy ra (≈ 5,5 %) |
| `fault=0.4` | ≈ 180–200 (361 × 0,56 ≈ 202, trừ các lời gọi không xảy ra vì case đã dừng) | ≈ 20 / ≈ 20 | 0 | 0,4³ = 0,064, kỳ vọng ≈ 23 lời gọi hỏng hẳn; mỗi case dừng ở lời gọi hỏng đầu tiên nên `requests` < 361 |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Điều kiện | Dự đoán | Đo được | Đúng/sai | Giải thích |
|---|---|---|---|---|
| `fault=0` | retries 0, fallback 0 | retries 0, fallback 0 | Đúng | Không có lỗi tiêm |
| `fault=0.05` | retries ≈ 19, failures 0 | retries 16, failures 0 | Đúng (sai lệch 3 retry) | 16/361 = 4,4 % lời gọi cần retry, gần p = 5 %; chênh 3 là dao động ngẫu nhiên |
| `fault=0.2` | retries ≈ 87, failures ≈ 3 | lần 1: retries 92, failures 0; lần 2: retries 97, failures 0 | Retry đúng, failures **sai** | Xem dưới |
| `fault=0.4` | retries 180–200, failures ≈ 20, `requests` < 361 | retries 191, failures 19, `requests` 335 | Đúng | 19 case dừng ở lời gọi hỏng đầu tiên nên mất 26 lời gọi logic |
| Mọi mức | `fallback_cases` = 0 | 0 ở cả 5 lần chạy thí nghiệm | Đúng | Agent dùng `try_call` và tự hạ cấp, CLI không phải ghi fallback |

Dự đoán sai: `failures` ở `fault=0.2`. Tôi đoán ≈ 3 nhưng hai lần chạy đều ra 0. Tôi kiểm
`mock-data/audit.jsonl` ngoài code nộp bài để xem cơ chế:

- Tỉ lệ lỗi thật đúng như cấu hình: 92/453 = 20,3 % (lần 1) và 97/458 = 21,2 % (lần 2) lời gọi
  server trả `503`. Server tiêm lỗi độc lập bằng `random()` không seed.
- Số lời gọi logic đi tới lần thử thứ 3 là 14 (lần 1) và 8 (lần 2). Kỳ vọng là 361 × 0,2² ≈ 14,4,
  nên phần này cũng đúng.
- Lần thử thứ 3 thành công với xác suất 0,8, nên xác suất cả 14 lời gọi đều qua là
  0,8^14 ≈ 4,4 % (lần 2: 0,8^8 ≈ 16,8 %).

Kết luận: cơ chế retry đúng như dự đoán. Kết quả 0 failures là dao động ngẫu nhiên hiếm, không
phải retry mạnh hơn tôi tính. Công thức kỳ vọng (361 × p³) đúng về trung bình, nhưng một lần chạy
với kỳ vọng < 3 failures có thể ra 0. Vì vậy tôi chạy thêm `fault=0.4` (mục 0b) để thấy ngưỡng
bắt đầu hạ cấp.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả 5 lần chạy dùng cùng một `workflow.py` (sha 2fc8681fefa0), khởi động lại
`day24 mock-server --fault-rate F` trước mỗi lần.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 2fc8681fefa0 | 361 | 361 | 0 | 0 | 0 |
| `fault=0.05` | 2fc8681fefa0 | 361 | 377 | 16 | 0 | 0 |
| `fault=0.2` | 2fc8681fefa0 | 361 | 453 | 92 | 0 | 0 |
| `fault=0.2 (lan 2)` | 2fc8681fefa0 | 361 | 458 | 97 | 0 | 0 |
| `fault=0.4` (bổ sung) | 2fc8681fefa0 | 335 | 526 | 191 | 19 | 0 |
| `final` (server không lỗi) | 2fc8681fefa0 | 361 | 361 | 0 | 0 | 0 |

Phân bố số lần lỗi liên tiếp trên mỗi lời gọi logic (đếm từ audit, chỉ để giải thích):

| Điều kiện | 0 lỗi | 1 lỗi (1 retry) | 2 lỗi (2 retry) | 3 lỗi (hỏng hẳn) |
|---|---|---|---|---|
| `fault=0.05` | 346 | 14 | 1 | 0 |
| `fault=0.2` | 283 | 64 | 14 | 0 |
| `fault=0.2 (lan 2)` | 272 | 81 | 8 | 0 |
| `fault=0.4` | 192 | 95 | 29 | 19 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05` và `fault=0.2` (2 lần chạy), retry
  che 100 % lỗi: `failures` = 0, 100/100 case có kết luận đầy đủ. Ở `fault=0.4`, 19/335 lời gọi
  logic (5,7 %) hỏng cả 3 lần, nên 19/100 case bị hạ cấp. Với 3 lần thử, tỉ lệ hỏng hẳn mỗi lời
  gọi là p³: 0,0125 % ở p = 0,05; 0,8 % ở p = 0,2; 6,4 % ở p = 0,4. Ngưỡng bắt đầu có hạ cấp
  thường xuyên nằm giữa 0,2 (kỳ vọng ≈ 2,9 lời gọi hỏng mỗi lần chạy) và 0,4 (đo được 19).
- **Vì sao `server_calls` > `requests` khi có lỗi?** Mỗi retry là một lời gọi server mới cho cùng
  một request logic, nên `server_calls − requests = retries` đúng ở mọi lần chạy:
  - `fault=0.05`: 377 − 361 = 16 (+4,4 %);
  - `fault=0.2`: 453 − 361 = 92 (+25,5 %) và 458 − 361 = 97 (+26,9 %);
  - `fault=0.4`: 526 − 335 = 191 (+57,0 %).

  `cache_hits` = 0 ở mọi lần chạy vì workflow không gọi trùng `(case_id, tool, args)` trong một
  case. Idempotency không giảm lời gọi ở đây, nhưng bảo đảm retry không sinh evidence trùng
  được trích dẫn.
- **Case nào bị fallback ở `fault=0.2`?** Không case nào: `fallback_cases` = 0 và `failures` = 0
  ở cả 2 lần chạy `fault=0.2`. Ở `fault=0.4` có 19 case bị agent tự hạ cấp (không qua fallback
  của CLI), ví dụ:
  - `L3A_MOCK_005`: `get_order` hỏng, 0 ref, verifier ghi `NO_EVIDENCE_CITED`;
  - `L3A_MOCK_093`: `get_policy` hỏng sau khi đã nhận 4 ref.

  Ảnh hưởng: các case này thành `insufficient_evidence` / `needs_investigation`, confidence 0,2,
  hoàn 0 BRL thay vì kết luận đúng (ví dụ `L3A_MOCK_005` đúng ra là `unavailable_order_paid`,
  hoàn 245,66 BRL). Trace của chúng vẫn có `task_assigned`, `handoff` và
  `verification_completed`, khác với fallback của CLI. Lần chạy `final` ở `fault=0` có 0 case
  hạ cấp, và đó là lần được chấm.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Tổng kết: naive crash ở 8/11 kịch bản; resilient không crash ở 11/11 (7 OK, 4 FALLBACK có kiểm soát).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`server_503_twice`:** naive crash ngay ở lời gọi đầu (1 call, `RuntimeError ... 503`).
  Resilient OK sau 4 calls với 2 retry. Cơ chế:
  - `classify()` thấy marker `503` / `unavailable` trong `TRANSIENT_MARKERS`, xếp lỗi là
    `ErrorKind.TRANSIENT`;
  - `_call_with_retry()` thử lại tối đa `max_attempts` = 3 lần, chờ
    `RetryPolicy.delay()` = 0,5 s × 2^(n−1) ± 25 % jitter.

  Đây đúng là cơ chế cứu 92–97 retry ở `fault=0.2` trong thí nghiệm của tôi.
- **`duplicate_calls`:** naive gọi server 5 lần cho các request trùng; resilient chỉ 2 lần
  (dedup 3). Cơ chế:
  - `idempotency_key(case_id, tool, args)` (SHA-256 của request dạng chuẩn) làm khoá cache
    `_results`;
  - `_inflight` gộp các lời gọi song song cùng khoá vào 1 future.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

Số liệu lấy từ `outputs/` và `traces/trace.jsonl` của lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?". Khách nói đã
  trả tiền nhưng không nêu số tiền hay ngày.
- **Agent và tool:** coordinator xếp lời khách vào nhóm `GENERAL`, giao `LOOKUP_ORDER` cho
  order-agent. `get_order` trả `data.found = false` kèm warning `entity not found in source
  system`, ref `ev_MOCK_GAwscHj7mCi099C3IhY_bbBY99Xik1cj`. Order-agent handoff `ORDER_NOT_FOUND`.
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, bên
  chịu trách nhiệm `unknown`, hành động `ESCALATE_TO_MANUAL_REVIEW`. Output chỉ trích 1 ref: bằng
  chứng của sự vắng mặt. Verifier `PASS`.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence **nói ngược** lời
  khách, ví dụ đơn có thật và đã giao đúng hạn. Ở đây không có evidence nào về đơn, nên không thể
  nói khách sai, cũng không thể hoàn tiền. Tôi không gọi `get_payments` vì đơn không tồn tại
  thì không có gì để kiểm. Cả 9/100 case có `found=false` đều xử lý như vậy.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** "Order be8e8221... arrived 22 days late. I want compensation."
- **Agent và tool (5 ref):**
  - order-agent `get_order` (`ev_MOCK_gv4FTevB...`): `order_delivered_customer_date`
    = 2018-01-08 17:35:24, hạn giao 2017-12-18;
  - shipment-agent `get_shipment` (`ev_MOCK_dVJazwSn...`): `delivered_at` = 2018-01-09
    19:35:24, `handed_to_carrier_at` = 2017-11-29 18:59:01, carrier `carrier_loggi`;
  - hai nguồn lệch 1 ngày về ngày giao, nên policy-agent gọi `get_policy("data_sources")`
    (`ev_MOCK_eMe8g6bI...`): "Carrier tracking (shipment) is authoritative over the order
    record". Tôi chọn shipment và ghi `data_conflicts` = `{field: delivered_at, sources: [order,
    shipment], selected_source: shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}`;
  - policy-agent `get_policy("late_delivery")` (`ev_MOCK_wGPH5QwC...`);
  - order-agent `get_order_items` (`ev_MOCK_7lapcN92...`): `shipping_limit_date`
    = 2017-12-04 03:31:44, `freight_value` = 14,10.
- **Suy luận:**
  - Ngày giao 2018-01-09 sau hạn 2017-12-18 tính theo ngày lịch: trễ 22 ngày. Lời khách nói
    "22 days" khớp với nguồn shipment; theo nguồn order thì chỉ trễ 21 ngày.
  - Seller bàn giao 2017-11-29 18:59, trước hạn bàn giao 2017-12-04 03:31, nên lỗi ở hãng vận
    chuyển.
- **Kết luận:** `late_delivery_logistics`, `action_required`, confidence 0,90 (0,95 trừ 0,05 vì
  có xung đột nguồn), hoàn 14,10 BRL tiền ship (`LATE_DELIVERY_FREIGHT_REFUND`, entity = order_id),
  bên chịu trách nhiệm `logistics_provider` / `carrier_loggi`.
- Ở case này xung đột **không đổi** kết luận (cả hai ngày đều trễ). Trong 6/100 case có xung đột
  (021, 022, 046, 063, 092, 094), không case nào đổi giữa trễ và đúng hạn khi đổi nguồn.

### 3.3 Một case tôi không chắc: `L3A_MOCK_082`

- **Lời khách:** "Where is the refund for canceled order ec07c952...?"
- **Agent và tool:**
  - order-agent `get_order`: `order_status = canceled`;
  - refund-agent `get_refunds` (`ev_MOCK_THRMB9be...`): 1 refund `rf_f18a5320bea10016`,
    109,71 BRL, `status = failed`, `failure_reason = issuer_declined`, gắn với
    `payment_reference = pay_faa0604f1fcbbb7e`;
  - policy-agent `get_policy("refund_sla")` (`ev_MOCK_UULrKGnP...`): "Re-issue the full refund
    amount; the payment provider failed it."
- **Kết luận của tôi:** `refund_failed`, `action_required`, confidence 0,95, hoàn lại 109,71 BRL,
  entity = `rf_f18a5320bea10016`, bên chịu trách nhiệm `payment_provider`.
- **Vì sao không chắc:** đơn này trả **hai phần**, 7,32 BRL bằng thẻ (`pay_faa0604f...`) và
  102,39 BRL bằng voucher (`pay_a8fa9073...`). Bản ghi refund ghi toàn bộ 109,71 BRL vào lần trả
  7,32 BRL bằng thẻ. Như vậy:
  1. Có thể nên tách 2 `refund_lines` theo từng payment (7,32 + 102,39) thay vì 1 dòng theo
     `refund_id`.
  2. Tôi không gọi `get_payments` nên không trích dẫn evidence về hai phần thanh toán này; nếu
     đáp án coi payment là nhóm evidence bắt buộc thì case bị trừ điểm evidence.
  3. Policy không nói rõ `entity_id` của dòng hoàn lại phải là `refund_id`, `payment_reference`
     hay `order_id`. Tôi chọn `refund_id` vì GUIDE liệt kê nó là một loại entity hợp lệ.

  Confidence 0,95 có lẽ quá cao cho case này.
- **Sẽ sửa thế nào:**
  - khi refund-agent thấy refund gắn với một payment nhỏ hơn số tiền refund, gọi thêm payment-agent;
  - so tổng các capture với số tiền refund và ghi `data_conflicts` cho trường `amount`;
  - hạ confidence xuống khoảng 0,7.

  Các lựa chọn khác tôi cũng chưa chắc:
  - bên chịu trách nhiệm cho `canceled_order_paid` / `unavailable_order_paid` là `platform`
    (policy không nói);
  - với `payment_mismatch` chọn `platform`, với `duplicate_charge` chọn `payment_provider`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | 100 case chia gần đều 11 loại (9 loại có 9 case, `canceled_order_paid` 10), mỗi case chỉ 1 đơn và 1 vấn đề rõ ràng. Luật của tôi đạt phân bố đó, nhưng dữ liệu thật thường có nhiều vấn đề chồng nhau (vừa trễ vừa thu thừa) mà workflow chỉ trả 1 `primary_issue`, nên độ đúng trên bộ này không suy ra được độ đúng trên sàn thật |
| Lời khiếu nại sinh từ mẫu câu | 100 lời khách chỉ có 18 mẫu câu tiếng Anh (sau khi thay order_id, số tiền, số ngày), nên bộ regex 6 nhóm của coordinator dẫn tới đúng hướng điều tra cho 100/100 case (ví dụ 30 câu nhóm `PAYMENT` → 27 vấn đề thanh toán + 3 đơn không tồn tại). Với tin nhắn thật (tiếng Bồ Đào Nha, sai chính tả, nhiều ý) regex sẽ bỏ sót và cần LLM qua `llm_gateway.py` có rule fallback; con số 100/100 này không có giá trị ngoài bộ mô phỏng |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi chỉ có một loại (`503`), độc lập, không có độ trễ mạng, không có lỗi kéo dài. Retry 3 lần che hết lỗi ở `fault=0.2` (0 failures, 2 lần chạy), nhưng với sự cố kéo dài vài giây thật thì cả 3 lần thử (tổng chờ ≈ 1,5 s) có thể cùng hỏng; kết luận "retry đủ tới `fault=0.2`" chỉ đúng với lỗi độc lập |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không thấy đáp án, nên các lựa chọn không có trong policy (bên chịu trách nhiệm cho đơn huỷ, `entity_id` của refund lỗi, độ lớn confidence) có thể bị chấm sai mà tôi không biết. Phân bố 11 loại đều nhau chỉ là dấu hiệu gián tiếp, không phải bằng chứng là kết luận đúng; nhân viên CSKH thật có thể chấp nhận nhiều cách xử lý hợp lý khác nhau |

## 5. Ghi nhận hỗ trợ

- **AI:** Claude Code (model Claude Opus 5.5, trong VS Code), dùng cho:
  - đọc đề và tóm tắt checkpoint;
  - viết script khám phá dữ liệu qua MCP (ngoài repo);
  - thiết kế và viết `src/student_agent/workflow.py`;
  - chạy lệnh `day24`, phân tích `runs.csv` và audit;
  - soạn `ARCHITECTURE.md` và báo cáo này;
  - viết code, test và script chụp màn hình cho phần bonus trong `advanced/`.

  Tôi đọc lại toàn bộ code và số liệu, và tự giải thích được từng luật trong `workflow.py`.
- **Tài liệu đã đọc:** README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `contracts/schemas/l3a-output-v2.schema.json`, `contracts/scoring/scoring-policy-v2.json`,
  nội dung 5 policy trả về từ `get_policy`.
- **Người đã trao đổi:** không trao đổi với học viên khác.

## 6. Bonus (nếu làm)

Tôi làm cả hai phần: MCP Apps và AG-UI. Code, hướng dẫn chạy và chi tiết thiết kế nằm trong
[`advanced/README.md`](../../advanced/README.md). Hai phần không sửa `workflow.py` và không
ghi vào `outputs/` hay `traces/trace.jsonl`. Sau khi chạy demo, `day24 verify` vẫn 9/9 PASS.

### 6.1 MCP Apps: màn hình duyệt case (`advanced/mcp_apps/`)

- **Tool `review_case`**
  - Có `_meta.ui.resourceUri` trỏ tới View `ui://case-review/review.html`, MIME
    `text/html;profile=mcp-app`.
  - View hiển thị: kết luận, các dòng hoàn tiền, bên chịu trách nhiệm, xung đột dữ liệu,
    timeline từ trace.
  - Mỗi `evidence_ref` hiện kèm phần nào của kết luận dùng nó. Bằng chứng không được dùng
    bị đánh dấu "unlinked".
- **Tool `flag_case`**
  - Có `visibility: ["app"]`: chỉ View gọi được, model không thấy.
  - Ghi vào `review/flags.jsonl`. Gọi lại với cùng tham số không ghi thêm dòng.
- **An toàn**
  - Kiểm `case_id` theo mẫu và phải có file trong `outputs/` (`../secrets` bị từ chối).
  - View chỉ nhận message từ `window.parent` và chỉ hiển thị bằng `textContent`.
- **Test:** `python -m pytest advanced/mcp_apps -q`, 11 passed.
- **Ảnh chụp:**
  - [021](../../advanced/mcp_apps/screenshots/review_L3A_MOCK_021.png)
  - [007](../../advanced/mcp_apps/screenshots/review_L3A_MOCK_007.png)
  - [082 (đã flag `REFUND_AMOUNT_DOUBT`)](../../advanced/mcp_apps/screenshots/review_L3A_MOCK_082.png)
- ⚠️ Giả định: host dùng để demo là host tối giản tôi tự viết (`demo_host.py`), không phải
  `basic-host` của ext-apps. Host này nạp View vào iframe `sandbox="allow-scripts"` và chặn
  View gọi tool không có `"app"` trong `visibility`.

### 6.2 AG-UI: xem điều tra trực tiếp và hỏi tiếp (`advanced/ag_ui/`)

- **Lượt điều tra**
  - `POST /agent` nhận `RunAgentInput` và trả về luồng SSE.
  - Server chạy `solve_case` thật qua `ResilientGateway`. Trong lúc chạy, nó phát:
    - `STEP_STARTED` / `STEP_FINISHED` cho từng agent;
    - `TOOL_CALL_START` / `ARGS` / `END` / `RESULT` cho từng lời gọi tool;
    - `STATE_DELTA` dạng JSON Patch cho timeline.
  - `TOOL_CALL_RESULT` ghi số lần thử và số lần retry, nên giao diện hiện được badge
    "retry ×n".
  - Lỗi thì kết thúc bằng `RUN_ERROR`, sau đó không gửi gì thêm.
- **Lượt hỏi tiếp** trong cùng thread: trả lời về số tiền hoàn, bên chịu trách nhiệm, bằng
  chứng, xung đột dữ liệu và lý do, dựa trên output vừa tạo.
  - Bộ trả lời viết theo luật, không gọi LLM.
  - Hỏi ở thread khác thì nhận câu "chưa có kết quả".
- **Test:** `python -m pytest advanced/ag_ui -q`, 6 passed. Các test kiểm:
  - thứ tự sự kiện khi có retry;
  - snapshot cộng các delta ra đúng output;
  - hỏi tiếp trong cùng thread và ở thread khác;
  - solver lỗi hoặc case lạ thì nhận `RUN_ERROR`.
- **Ảnh chụp:** [agui_timeline_chat.png](../../advanced/ag_ui/screenshots/agui_timeline_chat.png)
  - Case L3A_MOCK_015, mock server chạy với `--fault-rate 0.05`.
  - `get_order` hiện "retry ×1 ok", trạng thái done.
  - Ba câu hỏi tiếp đều có câu trả lời đúng với output.
