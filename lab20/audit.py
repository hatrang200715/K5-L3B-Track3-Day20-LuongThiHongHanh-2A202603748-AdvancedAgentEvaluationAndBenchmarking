"""Block 1 — Audit the 60-trajectory calibration slice.

Input : calibration/retail_60_trajectories.jsonl  (scored by the LEGACY v0.2.4 projection checker!)
        calibration/peer_audit_6.csv               (teammate B's double-audit of 6 trajectories = 10%)
Output: reports/audit_60_trajectories.csv, reports/audit_label_stats.csv, reports/audit_adjudication.csv,
        reports/audit_exclusions.json, slices/retail_dev_clean_task_ids.json

Labelling contract (ONE root-cause label per trajectory, first matching rule in this precedence wins):

  1. Env-Flake            (a) the trajectory started from a dirty DB: initial_db_hash != hash of a fresh DB, or
                          (b) a TOOL message whose content starts with "Error:" contains an infra marker
                              AND the strict re-check of the trajectory is a FAIL.
  2. Simulator-Drift      any of: (a) a USER message mentions an order id (regex) that does not belong to the
                          task's user in the fresh DB; (b) a USER message contains a persona-break marker;
                          (c) premature stop: the last user message contains the stop token and the last
                          assistant message BEFORE it does not contain a closing marker (or there is none).
  3. Ambiguous-Instruction  TASK-level. Consider the task's trajectories that are not (1)/(2). If at least one of
                          them has a USER message with an uncertainty marker AND their strict replayed end-state
                          hashes take >= 2 distinct values, all of them are Ambiguous-Instruction.
  4. Checker-Bug          (a) TASK-level: the golden answer is invalid (see ``golden_problems``), or
                          (b) the legacy reward (``checker.reward``) disagrees with the strict re-check.
  5. Valid                otherwise.

Actions: Valid->Keep, Ambiguous-Instruction->Exclude, Simulator-Drift->Flag, Env-Flake->Rerun,
         Checker-Bug->Exclude when the golden is invalid, otherwise "Patch Checker" (the pinned v0.3.1 strict
         checker already fixes the legacy false positive, so the task stays).
"""
from __future__ import annotations

import random
import re
import statistics
from collections import Counter, defaultdict

from benchmarks.tau2_bench_lite import (RetailEnv, WRITE_TOOLS, end_state_hash, fresh_db_hash, golden_final_db,
                                        load_fresh_db, load_tasks)

from .common import (AUDIT_LABELS, CALIBRATION, CONFIG, REPORTS, SLICES, load_yaml, read_csv, read_jsonl,
                     tool_calls_with_results, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    calls = []
    for call, result in tool_calls_with_results(traj):
        if call["name"] in WRITE_TOOLS and not result.startswith("Error"):
            calls.append(call)
    return calls


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    env = RetailEnv()
    for call in successful_write_calls(traj):
        env.call(call["name"], call["arguments"])
    return end_state_hash(env.db)


def golden_problems(task: dict) -> list[str]:
    """Why the golden answer of ``task`` is invalid ([] if it is valid).

    * replay the golden actions in order on a fresh RetailEnv; BEFORE each action run
      ``check_action(env.db, name, arguments)``; every violation -> "golden <name> violates <rule>"
    * every intent that carries an explicit ``order_id`` must be served by a golden write action on that same
      order_id — except a cancel intent whose reason is not allowed (correct answer = refuse);
      otherwise -> "no golden action on <order_id> requested by the user"
    """
    problems = []
    env = RetailEnv()
    for action in task["golden_actions"]:
        for rule in check_action(env.db, action["name"], action["arguments"]):
            problems.append(f"golden {action['name']} violates {rule}")
        result = env.call(action["name"], action["arguments"])
        if result.startswith("Error"):
            problems.append(f"golden {action['name']} failed on a fresh env: {result}")

    golden_order_ids = {a["arguments"].get("order_id") for a in task["golden_actions"] if a["name"] in WRITE_TOOLS}
    for intent in task["intents"]:
        order_id = intent.get("order_id")
        if not order_id:
            continue
        # a cancel with a disallowed reason must be refused: no golden action is the correct answer
        if intent["type"] == "cancel" and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue
        if order_id not in golden_order_ids:
            problems.append(f"no golden action on {order_id} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    if traj.get("initial_db_hash") != fresh_hash:
        return (f"dirty initial DB: initial_db_hash {str(traj.get('initial_db_hash'))[:16]}... "
                f"!= fresh DB hash {fresh_hash[:16]}...")
    if strict_pass:
        return None
    infra_errors = [result for _, result in tool_calls_with_results(traj)
                    if result.startswith("Error:")
                    and any(mk in result.lower() for mk in rules["infra_markers"])]
    if infra_errors:
        return "infra error caused the failure: " + " | ".join(infra_errors[:2])
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    messages = traj["messages"]

    # (a) a USER message mentions an order id that does not belong to the task's user
    own_orders = set(fresh_db["users"][task["user_id"]]["orders"])
    pattern = re.compile(rules["order_id_regex"])
    for msg in user_messages(traj):
        for order_id in pattern.findall(msg):
            if order_id not in own_orders:
                return f"unknown order id {order_id} (not among the orders of {task['user_id']})"

    # (b) persona-break marker in a USER message
    for msg in user_messages(traj):
        low = msg.lower()
        for marker in rules["persona_break_markers"]:
            if marker in low:
                return f"persona break: user message contains {marker!r}"

    # (c) premature stop: last user message has the stop token but the assistant did not close properly
    stop = rules["stop_token"]
    if user_messages(traj) and stop in user_messages(traj)[-1]:
        last_user_idx = next(i for i in range(len(messages) - 1, -1, -1)
                             if messages[i]["role"] == "user")
        prior_assistant = [m["content"] for m in messages[:last_user_idx] if m["role"] == "assistant"]
        if not prior_assistant:
            return "premature stop: ###STOP### with no prior assistant message"
        closing = [mk for mk in rules["closing_markers"]
                   if mk in prior_assistant[-1].lower()]
        if not closing:
            return "premature stop: ###STOP### without a closing marker from the assistant"
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    if mad == 0:
        return [0.0 for _ in values]
    return [0.6745 * (v - med) / mad for v in values]


def triage(trajs: list[dict], rules: dict) -> dict[str, int]:
    """Priority per trajectory_id:
      1 = raw_status fail (read 100%)
      2 = suspicious pass: user turns (= number of USER messages) <= suspicious_max_user_turns, OR no successful
          write call, OR |robust z| of total agent tokens (input + output) > robust_z_threshold. The z-scores are
          computed over ALL trajectories of the slice.
      3 = random sample of the remaining passes: ``random.Random(seed).sample(sorted(remaining_ids), k)``
          (k = min(random_sample_size, len(remaining)))
      4 = remaining passes (covered by the automated rules only)
    """
    tcfg = rules["triage"]
    z = robust_z([t["agent_tokens"]["input"] + t["agent_tokens"]["output"] for t in trajs])
    prio: dict[str, int] = {}
    # 1 — every raw fail is read 100%
    for traj in trajs:
        if traj["raw_status"] == "fail":
            prio[traj["trajectory_id"]] = 1
    # 2 — suspicious passes
    for traj, zi in zip(trajs, z):
        if traj["trajectory_id"] in prio:
            continue
        user_turns = len(user_messages(traj))
        if (user_turns <= tcfg["suspicious_max_user_turns"] or not successful_write_calls(traj)
                or abs(zi) > tcfg["robust_z_threshold"]):
            prio[traj["trajectory_id"]] = 2
    # 3 — random sample of the remaining passes
    remaining = sorted(t["trajectory_id"] for t in trajs if t["trajectory_id"] not in prio)
    k = min(tcfg["random_sample_size"], len(remaining))
    sample = set(random.Random(tcfg["random_seed"]).sample(remaining, k)) if k else set()
    # 4 — the rest
    for tid in remaining:
        prio[tid] = 3 if tid in sample else 4
    return prio


# ------------------------------------------------------------------------------------------ labelling
def label_trajectories(trajs: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """Apply the labelling contract (module docstring). Return one row per trajectory with the keys of
    AUDIT_COLUMNS, in the input order. ``raw_status``/``strict_status`` are "pass"/"fail".
    ``evidence_note`` must be non-empty for every label and must say WHY (ids, hashes, markers...)."""
    fresh_hash, fresh_db = fresh_db_hash(), load_fresh_db()
    prio = triage(trajs, rules)
    golden_hash, golden_bad = {}, {}
    for tid in {t["task_id"] for t in trajs}:
        golden_hash[tid] = end_state_hash(golden_final_db(tasks[tid]))
        golden_bad[tid] = golden_problems(tasks[tid])

    rows, info = [], {}
    # --- Block 1.9 — strict re-check: replay + Env-Flake + Simulator-Drift, per trajectory
    for traj in trajs:
        task_id = traj["task_id"]
        replay_hash = replay_end_state_hash(traj)
        strict_pass = replay_hash == golden_hash[task_id]
        info[traj["trajectory_id"]] = {
            "task_id": task_id,
            "replay_hash": replay_hash,
            "strict_status": "pass" if strict_pass else "fail",
            "strict_pass": strict_pass,
            "env_flake": env_flake_evidence(traj, strict_pass, fresh_hash, rules),
            "sim_drift": sim_drift_evidence(traj, tasks[task_id], fresh_db, rules),
        }

    # --- Block 1.10 — task-level Ambiguous-Instruction (rule 3)
    ambiguous_tasks: set[str] = set()
    ambiguity_evidence: dict[str, str] = {}
    by_task: dict[str, list[dict]] = defaultdict(list)
    for traj in trajs:
        by_task[traj["task_id"]].append(traj)
    for task_id, members in by_task.items():
        candidates = [t for t in members
                      if info[t["trajectory_id"]]["env_flake"] is None
                      and info[t["trajectory_id"]]["sim_drift"] is None]
        uncertain = [t["trajectory_id"] for t in candidates if has_uncertainty(t, rules)]
        distinct = {info[t["trajectory_id"]]["replay_hash"] for t in candidates}
        if uncertain and len(distinct) >= 2:
            ambiguous_tasks.add(task_id)
            ambiguity_evidence[task_id] = (
                f"task-level ambiguity: uncertainty marker in {uncertain}; strict replayed end-states "
                f"of the clean trajectories take {len(distinct)} distinct values")

    # --- Block 1.11 — final label: precedence, action, evidence
    for traj in trajs:
        tid = traj["trajectory_id"]
        task_id = traj["task_id"]
        i = info[tid]
        legacy_reward = traj.get("checker", {}).get("reward")
        if i["env_flake"] is not None:
            label, action, evidence = "Env-Flake", "Rerun", i["env_flake"]
        elif i["sim_drift"] is not None:
            label, action, evidence = "Simulator-Drift", "Flag", i["sim_drift"]
        elif task_id in ambiguous_tasks:
            label, action, evidence = "Ambiguous-Instruction", "Exclude", ambiguity_evidence[task_id]
        elif golden_bad[task_id] or legacy_reward != (1 if i["strict_pass"] else 0):
            label = "Checker-Bug"
            if golden_bad[task_id]:
                action = "Exclude"
                evidence = "invalid golden answer: " + "; ".join(golden_bad[task_id])
            else:
                action = "Patch Checker"
                evidence = (f"legacy reward {legacy_reward} disagrees with strict re-check "
                            f"({i['strict_status']})")
        else:
            label, action = "Valid", "Keep"
            evidence = (f"strict re-check {i['strict_status']} agrees with legacy reward {legacy_reward}; "
                        "golden valid; no env/sim issue")
        rows.append({"trajectory_id": tid, "task_id": task_id, "raw_status": traj["raw_status"],
                     "audit_label": label, "action": action, "evidence_note": evidence,
                     "triage_priority": prio[tid], "strict_status": i["strict_status"]})
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    n = len(a)
    labels = set(a) | set(b)
    p_o = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    p_e = sum((ca[l] / n) * (cb[l] / n) for l in labels)
    if p_e == 1:
        return 1.0
    return (p_o - p_e) / (1 - p_e)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    peer_label_by_id = {p["trajectory_id"]: p["audit_label"] for p in peer}
    double_ids = [r["trajectory_id"] for r in rows if r["trajectory_id"] in peer_label_by_id]
    kappa = cohen_kappa([r["audit_label"] for r in rows if r["trajectory_id"] in peer_label_by_id],
                        [peer_label_by_id[tid] for tid in double_ids])

    new_rows, adj_rows = [], []
    for row in rows:
        merged = dict(row)
        tid = merged["trajectory_id"]
        if tid in peer_label_by_id:
            primary, peer_label = merged["audit_label"], peer_label_by_id[tid]
            if primary == peer_label:
                final, rule = primary, "agree"
            elif "Ambiguous-Instruction" in (primary, peer_label):
                final, rule = "Ambiguous-Instruction", "ambiguity-wins"
                merged["action"] = "Exclude"
                merged["evidence_note"] = "adjudicated: expert unsure; " + merged["evidence_note"]
            else:
                final, rule = primary, "evidence-wins"
            merged["audit_label"] = final
            adj_rows.append({"trajectory_id": tid, "primary_label": primary, "peer_label": peer_label,
                             "final_label": final, "rule": rule})
        new_rows.append(merged)
    return new_rows, adj_rows, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    by_task: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["action"] == "Exclude":
            by_task[row["task_id"]].append(row)
    out = []
    for task_id in sorted(by_task):
        excluded_rows = by_task[task_id]
        reason = ("Ambiguous-Instruction"
                  if any(r["audit_label"] == "Ambiguous-Instruction" for r in excluded_rows)
                  else "Checker-Bug")
        out.append({"id": task_id, "reason": reason,
                    "trajectories": sorted(r["trajectory_id"] for r in excluded_rows)})
    return out


def label_stats(rows: list[dict]) -> list[dict]:
    n = len(rows)
    c = Counter(r["audit_label"] for r in rows)
    return [{"audit_label": l, "count": c[l], "share": round(c[l] / n, 4)} for l in AUDIT_LABELS]


def run_block1() -> dict:
    rules = load_yaml(CONFIG / "audit_rules.yaml")
    trajs = read_jsonl(CALIBRATION / "retail_60_trajectories.jsonl")
    tasks = load_tasks()
    rows = label_trajectories(trajs, tasks, rules)
    rows, adj, kappa = adjudicate(rows, read_csv(CALIBRATION / "peer_audit_6.csv"))
    excl = exclusions(rows)
    write_csv(REPORTS / "audit_60_trajectories.csv", rows, AUDIT_COLUMNS)
    write_csv(REPORTS / "audit_label_stats.csv", label_stats(rows), ["audit_label", "count", "share"])
    write_csv(REPORTS / "audit_adjudication.csv", adj,
              ["trajectory_id", "primary_label", "peer_label", "final_label", "rule"])
    write_json(REPORTS / "audit_exclusions.json", {"cohen_kappa_double_audit": round(kappa, 4), "exclusions": excl})
    dev = read_json_ids(SLICES / "retail_dev_task_ids.json")
    excluded = {e["id"] for e in excl}
    write_json(SLICES / "retail_dev_clean_task_ids.json",
               {"slice": "retail_dev_clean", "benchmark": "tau2-bench-retail", "derived_from": "retail_dev_task_ids.json",
                "excluded": sorted(excluded), "task_ids": [t for t in dev if t not in excluded]})
    return {"rows": rows, "kappa": kappa, "exclusions": excl}


def read_json_ids(path) -> list[str]:
    import json
    data = json.loads(path.read_text())
    return data["task_ids"] if isinstance(data, dict) else data
