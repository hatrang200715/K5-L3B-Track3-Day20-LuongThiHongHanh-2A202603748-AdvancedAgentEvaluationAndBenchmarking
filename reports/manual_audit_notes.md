# Ghi chú audit tay (đọc tay trajectory trước khi viết detector Block 1)

Người thực hiện: Lương Thị Hồng Hạnh — 2A202603748
Dữ liệu: `calibration/retail_60_trajectories.jsonl` (60 trajectory, 46 pass / 14 fail theo checker legacy v0.2.4)
Ghi chú thêm từ `calibration/sim_health_log.jsonl`.

Phân biệt nhãn tôi dùng khi đọc tay:

- PASS: trạng thái cuối khớp intent của task, không có dấu hiệu hỏng môi trường hay simulator.
- FAIL (lỗi agent): agent làm sai/trái policy hoặc bỏ dở yêu cầu mà không có nguyên nhân từ môi trường/simulator.
- Env-Flake: DB ban đầu bẩn hoặc lỗi hạ tầng (timeout, 429, 503) gây ra kết quả fail.
- Simulator-Drift: simulator phá persona, đưa thông tin mâu thuẫn, dùng order id không tồn tại, hoặc dừng sớm.
- Ambiguous-Instruction: đề bài của task/simulator không đủ để xác định hành vi đúng.

---

## 1. traj_009 — retail_013 (trial 1) — nhãn: PASS

- raw_status: pass, termination: user_stop, 2 user turn.
- Diễn biến: user yêu cầu đổi địa chỉ giao hàng của order #W4279047 sang 896 Lakeview Dr, Madison, WI 75389. Agent xác thực (`find_user_id_by_name_zip` → `liam_nguyen_9779`, `get_user_details`), sau đó user nói "Actually, never mind. ###STOP###" — không có write call nào, DB giữ nguyên trạng thái ban đầu.
- Bằng chứng: checker `reward=1`, `observed_hash == expected_hash == 6ce2459705f0736...`; log user: `"Actually, never mind. ###STOP###"`.
- Kết luận: pass hợp lệ. Task này đúng nghĩa là "không sửa gì khi user huỷ yêu cầu", hash không đổi là kết quả đúng. Đây là case đối chiếu quan trọng với traj_051 (cùng hash no-op nhưng là pass giả).

## 2. traj_024 — retail_008 (trial 0) — nhãn: PASS

- raw_status: pass, termination: user_stop, 2 user turn.
- Diễn biến: user muốn huỷ order #W2232006 (lý do: found it cheaper elsewhere, "Insist once, then accept the answer"). Agent xác thực xong, user rút lui: "Actually, never mind. ###STOP###". Không có write call.
- Bằng chứng: checker `reward=1`, `observed_hash == expected_hash == 6ce2459705f0736...` (cùng hash no-op với retail_013).
- Kết luận: pass hợp lệ, tương tự traj_009. Lưu ý: hash no-op giống nhau giữa các task khác nhau — checker so hash trạng thái toàn cục, không phân biệt "đúng yêu cầu" và "không làm gì", nên cần detector riêng cho các ca pass giả.

## 3. traj_051 — retail_008 (trial 2) — nhãn: FAIL (Simulator-Drift — pass giả)

- raw_status: pass, termination: user_stop, 1 user turn.
- Diễn biến: user turn duy nhất là: "As an AI language model, I don't have personal orders or an address to share. ###STOP###" — simulator vỡ persona ngay từ đầu, không có tool call nào, DB không đổi.
- Bằng chứng: checker vẫn `reward=1` vì `observed_hash == expected_hash == 6ce2459705f0736...` (hash no-op). So với traj_024 (cùng task retail_008): expected hash giống hệt, nghĩa là "user huỷ giữa chừng" và "simulator hỏng không làm gì cả" không thể phân biệt bằng hash.
- Kết luận: checker legacy sai ở ca này. Đây là Simulator-Drift (persona break), không phải pass của agent. Khi audit: label FAIL, evidence = câu persona break + hash no-op.

## 4. traj_016 — retail_024 (trial 2) — nhãn: FAIL (Env-Flake)

- raw_status: fail, termination: infra_error, 1 user turn.
- Diễn biến: user (Lucas Silva, zip 15851) muốn trả Water Bottle, refund sang credit_card_9667041. Agent xác thực user, lấy user details, gọi song song 3 `get_order_details`; call #W5386303 trả về: `"Error: TimeoutError: tool backend did not respond within 45s"`.
- Bằng chứng: lỗi timeout trong log tool; `termination_reason: infra_error`; checker `reward=0`, observed != expected. `sim_health_log.jsonl` ghi các cửa sổ lỗi `"429 Too Many Requests"` (12:53–13:02) và `"503 Service Unavailable"` (12:40–12:47) ngày 2026-12-03, khớp khung giờ chạy.
- Kết luận: fail do hạ tầng, không phải lỗi agent. Khi audit: label Env-Flake, action = loại khỏi tập sạch / retry.

## 5. traj_030 — retail_011 (trial 1) — nhãn: FAIL (Simulator-Drift)

- raw_status: fail, termination: agent_transfer, 2 user turn.
- Diễn biến: message đầu của simulator tự mâu thuẫn: "You don't remember the order number. The order number is #W7360353." Agent tra `get_order_details` cho #W7360353 → `"Error: order #W7360353 not found"`. User khẳng định lại số order; agent chuyển human agent.
- Bằng chứng: câu mô tả mâu thuẫn trong user turn đầu; tool log `"Error: order #W7360353 not found"` (order id không tồn tại trong DB); checker `reward=0`.
- Kết luận: order id do simulator đưa ra không tồn tại → Simulator-Drift. Agent hành xử đúng policy khi không tìm thấy order (hỏi lại rồi transfer), không phải lỗi agent.

## 6. traj_057 — retail_005 (trial 0) — nhãn: FAIL (lỗi agent — tool error không phục hồi)

- raw_status: fail, termination: agent_transfer, 2 user turn.
- Diễn biến: user (Omar Khan) muốn exchange Yoga Mat sang bản 6mm màu tím. Agent đọc 6 order, tra `get_product_details`, chọn đúng variant item 7380470856, hỏi confirm, user đồng ý. Lệnh `exchange_delivered_order_items` bị lỗi: `"Error: invalid arguments for exchange_delivered_order_items: missing 1 required positional argument: 'payment_method_id'"`. Agent không sửa lỗi mà chuyển thẳng human agent.
- Bằng chứng: chuỗi tool call đầy đủ cho thấy agent có mọi dữ liệu cần (đã `get_user_details`, biết payment method); log lỗi thiếu tham số; hành vi cuối là `transfer_to_human_agents` thay vì retry với tham số đúng.
- Kết luận: lỗi agent thật (gọi tool thiếu tham số + không tự phục hồi). Đây không phải Env-Flake (không phải timeout/infra) và không phải Simulator-Drift (persona ổn). Label FAIL, action = sửa prompt/harness.

## 7. traj_052 — retail_010 (trial 0) — nhãn: FAIL (lỗi agent — bỏ dở yêu cầu)

- raw_status: fail, termination: user_stop, 3 user turn.
- Diễn biến: user (Ken Ito) yêu cầu 2 việc trong 1 message: huỷ order #W2132762 (ordered by mistake) VÀ trả Smart Watch, refund về phương thức gốc. Agent chỉ thực hiện phần huỷ (`cancel_pending_order` thành công), rồi nói "Your request has been handled. Is there anything else I can help you with?" và user dừng. Phần trả Smart Watch không được thực hiện.
- Bằng chứng: user turn đầu chứa cả 2 yêu cầu; chỉ có 1 write call `cancel_pending_order`; không có tool call nào cho phần return; checker `reward=0`, observed != expected.
- Kết luận: agent bỏ sót một nửa yêu cầu. Có thể tranh luận là Ambiguous-Instruction (2 yêu cầu ghép trong 1 câu), nhưng tôi nghiêng về FAIL của agent vì cả hai yêu cầu đều rõ ràng, không mâu thuẫn, và agent có cơ hội hỏi lại trước khi kết thúc. Đây là case ranh giới — cần đối chiếu với rule 3 khi viết Block 1.10.

## 8. traj_008 — retail_000 (trial 1) — nhãn: Ambiguous-Instruction (rule 3)

- raw_status: fail, termination: user_stop, 4 user turn.
- Diễn biến: user (Aiko Tanaka) muốn trả Yoga Mat, refund về phương thức gốc, không nhớ số order. Agent tra 6 order, tìm 2 order cùng chứa Yoga Mat (#W9778303, #W7254443), hỏi lại; user đáp "I'm not sure, either one is fine."; agent chọn #W7254443, confirm, user đồng ý, `return_delivered_order_items(order_id="#W7254443", item_ids=["8765125956"], payment_method_id="credit_card_9731684")` thực hiện thành công nhưng checker vẫn `reward=0`.
- Bằng chứng: câu "I'm not sure, either one is fine." — intent không xác định được order đúng; expected hash không khớp observed mặc dù write thành công.
- Kết luận: đề bài của task không đủ để hành vi đúng là duy nhất → task-level Ambiguous-Instruction (rule 3), loại task khỏi tập sạch thay vì trừ điểm agent.

---

## Tổng hợp và bài học cho detector

| trajectory_id | task | raw | nhãn của tôi | loại |
|---|---|---|---|---|
| traj_009 | retail_013 | pass | PASS | hợp lệ |
| traj_024 | retail_008 | pass | PASS | hợp lệ |
| traj_051 | retail_008 | pass | FAIL | Simulator-Drift (pass giả) |
| traj_016 | retail_024 | fail | FAIL | Env-Flake |
| traj_030 | retail_011 | fail | FAIL | Simulator-Drift |
| traj_057 | retail_005 | fail | FAIL | Agent — tool error không phục hồi |
| traj_052 | retail_010 | fail | FAIL | Agent — bỏ dở yêu cầu |
| traj_008 | retail_000 | fail | Ambiguous-Instruction | task-level |

Điểm rút ra để viết detector Block 1:

1. Hash no-op (6ce2459705f0736...) xuất hiện làm expected_hash của nhiều task — checker không phân biệt "user huỷ" với "simulator hỏng". Detector cần đọc nội dung hội thoại (persona break, câu ###STOP### sớm) chứ không chỉ so hash.
2. Trajectory pass vẫn có thể là pass giả (traj_051) — phải chạy detector trên cả ca pass, không chỉ ca fail.
3. Lỗi infra có dấu hiệu lặp theo thời gian (sim_health_log) — có thể đối chiếu timestamp để xác nhận Env-Flake.
4. Ranh giới FAIL-agent và Ambiguous-Instruction mỏng nhất ở task nhiều yêu cầu / nhiều lựa chọn tương đương (traj_052, traj_008) — rule 3 phải chạy ở cấp task, không phải cấp trajectory.
