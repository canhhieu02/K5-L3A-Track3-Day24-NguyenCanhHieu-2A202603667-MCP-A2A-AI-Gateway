# Báo cáo Day 24 · Track 3 · Nguyễn Cảnh Hiếu · 2A202603667

Fork: https://github.com/canhhieu02/K5-L3A-Track3-Day24-NguyenCanhHieu-2A202603667-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
