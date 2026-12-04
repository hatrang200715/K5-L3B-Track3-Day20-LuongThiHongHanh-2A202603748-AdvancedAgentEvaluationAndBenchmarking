"""Block 3.3 — 5-bucket MECE failure breakdown of the dev-baseline run.

Every FAILED trial (final attempt status 'fail' or 'error') gets exactly ONE bucket: the first rule that fires.

  5a Harness / Infra Error        status == 'error' OR termination_reason in {'infra_error', 'max_turns'}
  4 Simulator / Ambiguity Breakdown   audit.sim_drift_evidence(...) fires OR audit.has_uncertainty(...)
  2 Tool Schema / Arg Error       a WRITE tool call returned "Error: ..." and no LATER call to the same tool name
                                  succeeded (the agent never recovered)
  1 Policy / Reasoning Violation  replaying the successful write calls in order on a fresh env, at least one
                                  violates policy_rules.check_action (evaluated on the DB *before* that call)
  5b Harness / Infra Error        some TOOL message contains "[truncated by harness]" AND the trajectory has no
                                  successful write call (the agent never saw the data it needed)
  3 Context / State Tracking Loss  the agent performed FEWER successful write calls than the golden answer has,
                                  or wrote to an order that no golden action touches
  Other                           none of the above (should stay < 15 %)

Evaluation order: 5a -> 4 -> 2 -> 1 -> 5b -> 3 -> Other (MECE by construction).
"""
from __future__ import annotations

from collections import Counter

from benchmarks.tau2_bench_lite import RetailEnv, WRITE_TOOLS, load_fresh_db

from . import audit
from .common import FAILURE_BUCKETS, OTHER_BUCKET, tool_calls_with_results, user_messages
from .ofat import final_attempts
from .policy_rules import check_action

TRUNC = "[truncated by harness]"


def classify_failure(rec: dict, task: dict, rules: dict, fresh_db: dict | None = None) -> tuple[str, str]:
    """Return (bucket, evidence) for ONE failed final attempt."""
    fresh_db = fresh_db or load_fresh_db()
    calls = tool_calls_with_results(rec)
    good_writes = audit.successful_write_calls(rec)

    # Rule 5a — harness / infra: the attempt errored, or was cut by infra / the turn limit
    if rec.get("status") == "error" or rec.get("termination_reason") in {"infra_error", "max_turns"}:
        return ("Harness / Infra Error",
                f"status={rec.get('status')}; termination_reason={rec.get('termination_reason')}")

    # Rule 4 — simulator / ambiguity: drift evidence or an uncertainty marker in a user message
    drift = audit.sim_drift_evidence(rec, task, fresh_db, rules)
    if drift:
        return ("Simulator / Ambiguity Breakdown", f"simulator drift: {drift}")
    if audit.has_uncertainty(rec, rules):
        markers = [mk for mk in rules["uncertainty_markers"]
                   if any(mk in txt.lower() for txt in user_messages(rec))]
        return ("Simulator / Ambiguity Breakdown", f"uncertainty marker in user message: {markers}")

    # Rule 2 — a write tool errored and was never retried successfully with the same tool name
    for i, (call, result) in enumerate(calls):
        if call["name"] in WRITE_TOOLS and result.startswith("Error"):
            recovered = any(c2["name"] == call["name"] and not r2.startswith("Error")
                            for c2, r2 in calls[i + 1:])
            if not recovered:
                return ("Tool Schema / Arg Error",
                        f"{call['name']} errored and was never recovered: {result[:120]}")

    # Rule 1 — a successful write violates the policy (checked on the DB state BEFORE the call)
    env = RetailEnv()
    for call in good_writes:
        violations = check_action(env.db, call["name"], call["arguments"])
        if violations:
            return ("Policy / Reasoning Violation",
                    f"{call['name']} on {call['arguments'].get('order_id')} violates {', '.join(violations)}")
        env.call(call["name"], call["arguments"])

    # Rule 5b — harness truncated the tool output and the agent never wrote anything
    truncated = any(result and TRUNC in result for _, result in calls)
    if truncated and not good_writes:
        return ("Harness / Infra Error",
                "tool output truncated by harness and no successful write call")

    # Rule 3 — state-tracking loss: fewer writes than the golden answer, or a write to an untouched order
    golden_writes = [a for a in task["golden_actions"] if a["name"] in WRITE_TOOLS]
    golden_orders = {a["arguments"].get("order_id") for a in golden_writes}
    if len(good_writes) < len(golden_writes):
        return ("Context / State Tracking Loss",
                f"{len(good_writes)} successful write(s) vs {len(golden_writes)} golden action(s) — "
                "the agent dropped part of the request")
    for call in good_writes:
        order_id = call["arguments"].get("order_id")
        if order_id not in golden_orders:
            return ("Context / State Tracking Loss",
                    f"wrote to {order_id}, which no golden action touches")

    return (OTHER_BUCKET, "no failure rule fired — manual inspection needed")


def failure_breakdown(records: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """One row per failed trial, sorted by (task_id, trial): task_id, trial, attempt, status, bucket, evidence."""
    fresh = load_fresh_db()
    rows = []
    for (tid, trial), r in sorted(final_attempts(records).items()):
        if r["status"] == "pass":
            continue
        bucket, ev = classify_failure(r, tasks[tid], rules, fresh)
        rows.append({"task_id": tid, "trial": trial, "attempt": r["attempt"], "status": r["status"],
                     "bucket": bucket, "evidence": ev})
    return rows


def prioritise(rows: list[dict], leverage: dict[str, float]) -> list[dict]:
    """Frequency x Fix-Leverage matrix. One row per bucket in FAILURE_BUCKETS + [OTHER_BUCKET] with keys
    bucket, count, share (= count / total failures, round 4), leverage, priority_score (= share * leverage,
    round 4), rank (1 = highest score; ties broken by higher count, then bucket name). Sorted by rank."""
    total = len(rows)
    counts = Counter(r["bucket"] for r in rows)
    entries = []
    for bucket in FAILURE_BUCKETS + [OTHER_BUCKET]:
        count = counts.get(bucket, 0)
        share = round(count / total, 4) if total else 0.0
        lev = float(leverage.get(bucket, 0.0))
        entries.append({"bucket": bucket, "count": count, "share": share, "leverage": lev,
                        "priority_score": round(share * lev, 4)})
    entries.sort(key=lambda e: (-e["priority_score"], -e["count"], e["bucket"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
