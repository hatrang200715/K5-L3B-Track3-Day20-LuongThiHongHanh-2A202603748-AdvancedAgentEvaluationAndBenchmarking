# Report C-M1 — LuongThiHongHanh-2A202603748

Frozen at `2026-12-04T17:01:50+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `dac13471cfe4` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.15.0)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — longest user-simulator failure streak lasted 12.0 min, within the 15 min window; spend 0.00 USD of 15.00 USD budget

## 1. Audit of the 60-trajectory calibration slice (Gate 1)
| audit_label | count | share |
|---|---|---|
| Valid | 38 | 0.6333 |
| Ambiguous-Instruction | 6 | 0.1 |
| Checker-Bug | 7 | 0.1167 |
| Simulator-Drift | 5 | 0.0833 |
| Env-Flake | 4 | 0.0667 |

Double audit (6 trajectories = 10 %): Cohen's κ = **0.3571**

| trajectory_id | primary_label | peer_label | final_label | rule |
|---|---|---|---|---|
| traj_010 | Valid | Ambiguous-Instruction | Ambiguous-Instruction | ambiguity-wins |
| traj_024 | Simulator-Drift | Simulator-Drift | Simulator-Drift | agree |
| traj_029 | Env-Flake | Simulator-Drift | Env-Flake | evidence-wins |
| traj_035 | Valid | Valid | Valid | agree |
| traj_040 | Ambiguous-Instruction | Ambiguous-Instruction | Ambiguous-Instruction | agree |
| traj_058 | Checker-Bug | Valid | Checker-Bug | evidence-wins |

Exclusion log (task level):

| id | reason | trajectories |
|---|---|---|
| retail_000 | Ambiguous-Instruction | traj_008 traj_040 traj_049 |
| retail_006 | Checker-Bug | traj_027 traj_032 |
| retail_007 | Ambiguous-Instruction | traj_010 |
| retail_011 | Ambiguous-Instruction | traj_033 traj_048 |
| retail_031 | Checker-Bug | traj_038 traj_046 traj_056 |

> TEAM NOTE: explain one Checker-Bug and one Simulator-Drift case in your own words (quote the trajectory).

**Checker-Bug — task retail_031 (traj_038, traj_046, traj_056), action: Exclude.** 
Golden answer của task này sử dụng `return_delivered_order_items` để hoàn tiền vào một thẻ không phải phương thức thanh toán ban đầu hoặc gift card của user, vi phạm trực tiếp rule R3 trong policy.md. Khi replay trên môi trường mới, `check_action` đã phát hiện vi phạm ngay trước khi thực thi lệnh. Tuy nhiên, checker legacy v0.2.4 vẫn chấm `reward=1` ở traj_038 và traj_056 vì chỉ kiểm tra trạng thái order, không kiểm tra nơi nhận tiền hoàn. Do golden answer đã sai, toàn bộ task không còn đáng tin cậy và cần bị loại khỏi tập dữ liệu sạch.

**Simulator-Drift — traj_051 (retail_008, trial 2), action: Flag.** 
Ngay từ đầu, simulator đã bị lỗi persona khi trả về: "As an AI language model, I don't have personal orders or an address to share. ###STOP###". Không có tool call nào được thực hiện và DB không thay đổi, nhưng checker legacy vẫn chấm `reward=1` vì trạng thái DB trùng với expected hash của một thao tác no-op. Điều này cũng xảy ra ở traj_024 khi user chủ động hủy yêu cầu. Đây là một false pass: checker chỉ so sánh trạng thái DB nên không phân biệt được user thực sự hủy yêu cầu với simulator bị lỗi. Vì vậy, detector cần kiểm tra cả nội dung hội thoại, đặc biệt là dấu hiệu vỡ persona và dừng bất thường, thay vì chỉ dựa vào DB hash.

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  | 100 |  |  | 47 | 0.47 |  |
| Reference (GV) | ref | ref | ref | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  |  |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

OFAT trên cùng bộ task (100 trial): Run 0 (Local) đạt pass^1 0.4300 và Run 3 (Ref) đạt 0.9000, tổng gap +47 passes (+47.0 percentage points). Từng layer: Δ_Harness +24 passes (51.1% của gap), Δ_Simulator +7 passes (14.9% của gap), Δ_Model +16 passes (34.0% của gap). Layer lớn nhất là Harness (|Δ| = 24 passes), nên sửa layer Harness là priority #1. Residual tái lập so với GV reference: +0 passes (reference 90/100, pass^1 0.9000).

## 3. Dev baseline (Gate 3)
Metadata: domain/SHA = `tau2-bench-retail`/`7c1e4b9a2f05`, N = 45, k = 4, n = 4, simulator = `usersim-ref-2026-08-20`, config = {'harness': 'team', 'simulator': 'ref', 'model': 'team'}

| metric | value | 95% CI |
|---|---|---|
| pass^1 | 0.4722 | Wilson [0.4006, 0.545] |
| pass^4 | 0.3333 | bootstrap [0.2, 0.4667] |

pass^j curve: j=1: 0.472, j=2: 0.415, j=3: 0.372, j=4: 0.333

| unit economics | value |
|---|---|
| attempts (incl. retries) / trials / solved | 190 / 180 / 85 |
| target-agent cost, all attempts (USD) | 1.3636 |
| **cost per solved task (USD)** | 0.0160 |
| **latency per solved task (s)** | 25.89 |
| P50 / P95 latency of solved trials (s) | 12.62 / 19.39 |
| eval overhead — user simulator (USD) | 1.0714 |

### 5-bucket failure breakdown
| rank | bucket | count | share | leverage | priority_score |
|---|---|---|---|---|---|
| 1 | Harness / Infra Error | 70 | 0.7368 | 0.9 | 0.6631 |
| 2 | Tool Schema / Arg Error | 9 | 0.0947 | 0.7 | 0.0663 |
| 3 | Policy / Reasoning Violation | 7 | 0.0737 | 0.6 | 0.0442 |
| 4 | Context / State Tracking Loss | 8 | 0.0842 | 0.4 | 0.0337 |
| 5 | Simulator / Ambiguity Breakdown | 1 | 0.0105 | 0.2 | 0.0021 |
| 6 | Other | 0 | 0.0 | 0.0 | 0.0 |

'Other' share = 0.0% (gate: ≤ 15 %). Top-2 for sprint N21: **Harness / Infra Error**, **Tool Schema / Arg Error**.

> TEAM NOTE: for each of the top-2 buckets, describe the concrete fix you will ship in N21 and the metric you expect to move.

1. **Harness / Infra Error — 70/95 failure (73.7%), trong đó 67 ca là "tool output truncated by harness and no
   successful write call".** Agent đọc nhiều order cùng lúc (`get_order_details` trả JSON rất dài), harness cắt
   ngắn kết quả tool nên agent không bao giờ thấy dữ liệu cần thiết và không viết được lệnh nào. Fix trong N21:
   (a) tăng giới hạn truncation cho các read tool trong agent_harness, và (b) nén kết quả `get_order_details`
   về các trường thực sự cần cho quyết định (items, status, payment_history) thay vì dump toàn bộ object.
   Metric kỳ vọng: share bucket Harness/Infra trong failure_breakdown giảm từ 73.7% xuống dưới 20%, kéo pass^1
   của baseline tăng theo.
2. **Tool Schema / Arg Error — 9/95 (9.5%), cả 9 ca đều thiếu đúng 1 tham số bắt buộc (address, reason hoặc
   payment_method_id) và agent không retry mà chuyển thẳng human agent.** Fix trong N21: thêm bước tự-phục hồi
   vào harness — khi nhận `Error: invalid arguments for <tool>: missing ...`, agent phải đọc lại schema của tool
   và gọi lại đúng một lần với tham số còn thiếu, chỉ chuyển human agent nếu lần thứ hai vẫn lỗi. Metric kỳ vọng:
   bucket Tool Schema về ~0, cost per solved task giảm (bớt attempt bỏ đi) và số lệnh
   `transfer_to_human_agents` không cần thiết giảm.

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
