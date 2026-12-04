"""Block 3.4 — build, validate and freeze baseline_manifest.yaml (Gate 4)."""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .common import BENCH_DIR, CONFIG, HARNESS_DIR, ROOT, SLICES, load_yaml
from .preflight import check_lockfile, sha256_file, tree_sha256, verify_checksums, verify_harness_pin

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ICT = timezone(timedelta(hours=7))
EXCLUSION_REASONS = {"Ambiguous-Instruction", "Checker-Bug"}


def read_ids(path: Path) -> list[str]:
    data = json.loads(Path(path).read_text())
    return data["task_ids"] if isinstance(data, dict) else data


def harness_commit_sha(path: Path = HARNESS_DIR) -> dict:
    """Commit SHA of the team harness.
    * inside a git work tree whose top level is this lab folder: ``git rev-parse HEAD`` + ``dirty`` =
      (``git status --porcelain -- <path>`` non-empty), source "git";
    * otherwise (e.g. a zip hand-out, or the lab unpacked inside some unrelated outer repository whose HEAD says
      nothing about this harness): sha1 of the tree_sha256 string of the harness folder, source "content-sha1",
      dirty False.
    Return {"sha": 40-hex, "source": ..., "dirty": bool}."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        if Path(top).resolve() != ROOT.resolve():
            raise subprocess.CalledProcessError(1, "git")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=path, capture_output=True,
                               text=True, check=True).stdout.strip() != ""
        if SHA1_RE.match(sha):
            return {"sha": sha, "source": "git", "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        pass
    return {"sha": hashlib.sha1(tree_sha256(path).encode()).hexdigest(), "source": "content-sha1", "dirty": False}


def compute_budget_cap(full_run_cost_usd: float, sprint_plan: dict) -> float:
    """Hard budget cap for N21-N23 = full_run_cost x (sum of sprint full_runs + regression_runs) x (1 + safety_margin),
    rounded UP to the next cent (beware float noise: round to 6 decimals before the ceiling)."""
    runs = sum(s["full_runs"] for s in sprint_plan["sprints"].values()) + sprint_plan["regression_runs"]
    cap = full_run_cost_usd * runs * (1 + sprint_plan["safety_margin"])
    # round AWAY from the cent boundary first, so float noise cannot push 0.09 up to 0.10
    return math.ceil(round(cap * 100, 6)) / 100


def build_manifest(team_name: str, baseline: dict, exclusions: list[dict], k: int, n_trials: int,
                   harness: str = "team", simulator: str = "ref", model: str = "team",
                   frozen_at: str | None = None) -> dict:
    """Assemble the manifest following the template in the lab guide (same keys, same order).

    * benchmark.repo_commit_sha  <- PIN.json commit_sha (only if the tree hash still matches PIN.json, else raise)
    * benchmark.task_ids_sha256  <- sha256 of the ORIGINAL slices/retail_dev_task_ids.json (must match SHA256SUMS)
    * benchmark.total_tasks      <- number of ids in that file; also add evaluated_tasks (after exclusions)
    * harness.git_commit_sha     <- harness_commit_sha() (the team's own commit) + sha_source + dirty
    * harness.release_sha / release_tree_match <- agent_harness/PIN.json and verify_harness_pin(HARNESS_DIR)
    * harness.system_prompt_sha256 <- sha256 of the prompt file of the harness used for the baseline
    * models.*                   <- SNAPSHOT ids (never aliases) + params from config/models.yaml
    * protocol.hard_budget_cap_usd_n21_n23 <- compute_budget_cap(baseline full_run_cost_usd, sprint_plan)
    * baseline_metrics           <- rounded: rates 4 d.p., USD 4 d.p., seconds 2 d.p.
    * environment                <- python version, requirements.lock sha256 and the INSTALLED versions
                                    (check_lockfile); refuse to build if the lockfile check fails
    """
    registry = load_yaml(CONFIG / "models.yaml")
    guard = load_yaml(CONFIG / "eval_config.yaml")["guardrails"]
    pin = json.loads((BENCH_DIR / "PIN.json").read_text())
    rel = baseline["reliability"]
    econ = baseline["economics"]

    # refuse unpinned benchmark / wrong slice / broken lockfile
    if not tree_sha256(BENCH_DIR) == pin["tree_sha256"]:
        raise ValueError("benchmark tree no longer matches PIN.json — refusing to freeze the manifest")
    task_ids_file = SLICES / "retail_dev_task_ids.json"
    if not verify_checksums(SLICES / "SHA256SUMS").get("retail_dev_task_ids.json"):
        raise ValueError("slices/retail_dev_task_ids.json does not match SHA256SUMS")
    lock = check_lockfile(ROOT / "requirements.lock")
    if not lock["ok"]:
        raise ValueError("installed packages do not match requirements.lock: " + "; ".join(lock["mismatches"]))

    hc = harness_commit_sha(HARNESS_DIR)
    release = verify_harness_pin(HARNESS_DIR)
    prompt_sha = sha256_file(ROOT / registry["harnesses"][harness]["system_prompt"])
    cap = compute_budget_cap(econ["full_run_cost_usd"], load_yaml(CONFIG / "sprint_plan.yaml"))
    total_ids = read_ids(task_ids_file)
    excluded_ids = sorted({e["id"] for e in exclusions})
    frozen_at = frozen_at or datetime.now(ICT).isoformat(timespec="seconds")

    return {
        "team_name": team_name,
        "frozen_at": frozen_at,
        "benchmark": {
            "name": "tau2-bench-retail",
            "repo_commit_sha": pin["commit_sha"],
            "tree_sha256": pin["tree_sha256"],
            "task_ids_sha256": sha256_file(task_ids_file),
            "total_tasks": len(total_ids),
            "evaluated_tasks": len(total_ids) - len(excluded_ids),
            "audit_exclusions": [{"id": e["id"], "reason": e["reason"]} for e in exclusions],
        },
        "harness": {
            "git_commit_sha": hc["sha"],
            "sha_source": hc["source"],
            "dirty": hc["dirty"],
            "release_sha": release["release_sha"],
            "release_tree_match": release["ok"],
            "system_prompt_sha256": prompt_sha,
        },
        "models": {
            "target_model": registry["targets"][model]["snapshot"],
            "target_model_params": registry["targets"][model]["params"],
            "user_simulator": registry["simulators"][simulator]["snapshot"],
            "user_simulator_params": registry["simulators"][simulator]["params"],
        },
        "protocol": {
            "k": k,
            "n_trials": n_trials,
            "max_turns": guard["max_turns"],
            "max_budget_usd_per_run": guard["max_budget_usd"],
            "hard_budget_cap_usd_n21_n23": cap,
        },
        "baseline_metrics": {
            "pass_1": round(rel["pass_1"], 4),
            "pass_k": round(rel["pass_k"], 4),
            "ci_95_pass_k": [round(rel["pass_k_bootstrap_ci"][0], 4), round(rel["pass_k_bootstrap_ci"][1], 4)],
            "cost_per_solved_task_usd": round(econ["cost_per_solved_task_usd"], 4),
            "latency_per_solved_task_sec": round(econ["latency_per_solved_task_sec"], 2),
            "p95_latency_sec": round(econ["p95_latency_sec"], 2),
            "eval_overhead_usd": round(econ["eval_overhead_usd"], 4),
        },
        "environment": {
            "python": lock["python"],
            "requirements_lock_sha256": sha256_file(ROOT / "requirements.lock"),
            "packages": lock["packages"],
        },
    }


def validate_manifest(m: dict) -> list[str]:
    """Gate 4 checks. Return problems (empty == OK):
      * team_name set and not a template placeholder (contains '<' or '>');
      * frozen_at parses as ISO-8601 WITH a timezone offset;
      * benchmark.repo_commit_sha and harness.git_commit_sha are 40 lowercase hex;
        benchmark.task_ids_sha256 and harness.system_prompt_sha256 are 64 lowercase hex;
      * models.target_model / models.user_simulator present and contain neither 'latest' nor 'preview';
      * protocol: 1 <= k <= n_trials (ints) and hard_budget_cap_usd_n21_n23 > 0;
      * baseline_metrics: pass_1, pass_k in [0, 1]; ci_95_pass_k = [lo, hi] with lo <= pass_k <= hi;
        cost/latency/overhead values >= 0;
      * every audit_exclusions entry has id and reason in {Ambiguous-Instruction, Checker-Bug}.
      * harness.dirty is not True: a manifest frozen from uncommitted harness changes is not reproducible.
    """
    problems = []

    team = m.get("team_name")
    if not team or "<" in str(team) or ">" in str(team):
        problems.append("team_name is missing or a template placeholder")

    frozen = m.get("frozen_at")
    try:
        parsed = datetime.fromisoformat(str(frozen))
        if parsed.utcoffset() is None:
            raise ValueError("no timezone")
    except (TypeError, ValueError):
        problems.append("frozen_at must be an ISO-8601 timestamp WITH a timezone offset")

    bench = m.get("benchmark") or {}
    harness = m.get("harness") or {}
    if not SHA1_RE.match(str(bench.get("repo_commit_sha", ""))):
        problems.append("benchmark.repo_commit_sha must be 40 lowercase hex")
    if not SHA1_RE.match(str(harness.get("git_commit_sha", ""))):
        problems.append("harness.git_commit_sha must be 40 lowercase hex")
    if not SHA256_RE.match(str(bench.get("task_ids_sha256", ""))):
        problems.append("benchmark.task_ids_sha256 must be 64 lowercase hex")
    if not SHA256_RE.match(str(harness.get("system_prompt_sha256", ""))):
        problems.append("harness.system_prompt_sha256 must be 64 lowercase hex")

    models = m.get("models") or {}
    for key in ("target_model", "user_simulator"):
        value = str(models.get(key, ""))
        if not value or "latest" in value or "preview" in value:
            problems.append(f"models.{key} must be a pinned snapshot id, got {value or 'missing'!r}")

    protocol = m.get("protocol") or {}

    def _int(x):
        return isinstance(x, int) and not isinstance(x, bool)

    k, n = protocol.get("k"), protocol.get("n_trials")
    if not _int(k) or not _int(n) or not (1 <= k <= n):
        problems.append(f"protocol needs ints with 1 <= k <= n_trials, got k={k!r}, n_trials={n!r}")
    cap = protocol.get("hard_budget_cap_usd_n21_n23")
    if not (isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap > 0):
        problems.append(f"protocol.hard_budget_cap_usd_n21_n23 must be > 0, got {cap!r}")

    metrics_ = m.get("baseline_metrics") or {}
    for key in ("pass_1", "pass_k"):
        value = metrics_.get(key)
        if not (isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1):
            problems.append(f"baseline_metrics.{key} must be within [0, 1], got {value!r}")
    ci = metrics_.get("ci_95_pass_k")
    if not (isinstance(ci, (list, tuple)) and len(ci) == 2 and ci[0] <= metrics_.get("pass_k", 1) <= ci[1]):
        problems.append(f"baseline_metrics.ci_95_pass_k must bracket pass_k, got {ci!r}")
    for key in ("cost_per_solved_task_usd", "latency_per_solved_task_sec", "p95_latency_sec",
                "eval_overhead_usd"):
        value = metrics_.get(key)
        if not (isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0):
            problems.append(f"baseline_metrics.{key} must be >= 0, got {value!r}")

    for e in bench.get("audit_exclusions", []) or []:
        if not isinstance(e, dict) or not e.get("id") or e.get("reason") not in EXCLUSION_REASONS:
            problems.append(f"audit_exclusions entry invalid: {e!r} (needs id + reason in {sorted(EXCLUSION_REASONS)})")

    if harness.get("dirty") is True:
        problems.append("harness.dirty is True — freeze the manifest from committed harness changes only")
    return problems


def write_manifest(m: dict, path: Path) -> None:
    problems = validate_manifest(m)
    if problems:
        raise ValueError("manifest invalid:\n - " + "\n - ".join(problems))
    path.write_text("# Frozen baseline contract — Milestone C-M1. Do NOT edit by hand after the freeze.\n"
                    + yaml.safe_dump(m, sort_keys=False, allow_unicode=True), encoding="utf-8")
