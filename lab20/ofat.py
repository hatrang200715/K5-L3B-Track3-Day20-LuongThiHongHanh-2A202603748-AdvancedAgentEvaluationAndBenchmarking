"""Block 2 — Replicate & OFAT gap attribution.

Run 0 (Local) team harness / local sim / team model
Run 1         REF harness  / local sim / team model     Δ_Harness   = Run1 - Run0
Run 2         ref harness  / REF sim   / team model     Δ_Simulator = Run2 - Run1
Run 3 (Ref)   ref harness  / ref sim   / REF model      Δ_Model     = Run3 - Run2

All four runs MUST use the same task-id file, the same n_trials and finish without hitting the budget cap,
otherwise the attribution is not causal. Scores are computed on integer PASS COUNTS (final attempt of every
(task, trial)), so that Δs add up EXACTLY to the gap — never on rounded floats.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from eval_runner import run as run_eval  # noqa: E402

from .common import REPORTS, RUNS, SLICES, read_jsonl, write_csv  # noqa: E402

FACTORS = ("harness", "simulator", "model")
DELTA_NAMES = {"harness": "Δ_Harness", "simulator": "Δ_Simulator", "model": "Δ_Model"}
OFAT_COLUMNS = ["run", "harness", "simulator", "model", "changed_factor", "task_set_sha256", "trials", "passes",
                "pass_1", "delta_passes", "delta_pass_1", "attribution"]


def build_ofat_plan(local: dict | None = None, ref: dict | None = None) -> list[dict]:
    """Return the 4 run configs. Each item: {"run": str, "harness", "simulator", "model", "changed_factor"}.
    Run names: "Run 0 (Local)", "Run 1", "Run 2", "Run 3 (Ref)". ``changed_factor`` is None for Run 0, then the
    factor switched from local to ref, in FACTORS order."""
    local = local or {"harness": "team", "simulator": "local", "model": "team"}
    ref = ref or {"harness": "ref", "simulator": "ref", "model": "ref"}
    plan = [{"run": "Run 0 (Local)", **local, "changed_factor": None}]
    for i, factor in enumerate(FACTORS, start=1):
        cfg = dict(plan[-1])  # cumulative: run i keeps run i-1's config and switches ONE factor
        cfg.pop("run", None)
        cfg.pop("changed_factor", None)
        cfg[factor] = ref[factor]
        name = "Run 3 (Ref)" if i == len(FACTORS) else f"Run {i}"
        plan.append({"run": name, **cfg, "changed_factor": factor})
    return plan


def validate_ofat_plan(plan: list[dict]) -> list[str]:
    """Return problems (empty == valid OFAT). A valid plan:
      * has len(FACTORS) + 1 runs and Run 0 has changed_factor None;
      * between run i-1 and run i EXACTLY one of FACTORS differs, and it equals plan[i]["changed_factor"];
      * every factor is changed exactly once (so the last run differs from Run 0 in every factor)."""
    problems = []
    if len(plan) != len(FACTORS) + 1:
        return [f"expected {len(FACTORS) + 1} runs, got {len(plan)}"]
    if plan[0].get("changed_factor") is not None:
        problems.append("Run 0 must have changed_factor None")
    changed = []
    for i in range(1, len(plan)):
        prev, cur = plan[i - 1], plan[i]
        diff = [f for f in FACTORS if prev.get(f) != cur.get(f)]
        cf = cur.get("changed_factor")
        if len(diff) != 1 or diff[0] != cf:
            problems.append(f"{cur.get('run')}: switched {diff or 'nothing'} but changed_factor={cf!r}")
        changed.append(cf)
    if sorted(c for c in changed if c in FACTORS) != sorted(FACTORS):
        problems.append(f"each factor must be switched exactly once, got {changed}")
    return problems


def final_attempts(records: list[dict]) -> dict[tuple[str, int], dict]:
    """{(task_id, trial): record of the LAST attempt (highest attempt index)} — earlier attempts are retries."""
    fin: dict[tuple[str, int], dict] = {}
    for rec in records:
        key = (rec["task_id"], rec["trial"])
        if key not in fin or rec["attempt"] > fin[key]["attempt"]:
            fin[key] = rec
    return fin


def score(records: list[dict]) -> tuple[int, int]:
    """(passes, trials) over final attempts; a trial whose final attempt is 'error' counts as a failure."""
    fin = final_attempts(records)
    return sum(r["status"] == "pass" for r in fin.values()), len(fin)


def run_ofat(task_ids_file: Path, n_trials: int, budget_per_run: float, out_root: Path,
             plan: list[dict] | None = None) -> list[dict]:
    """Execute the plan with eval_runner.run (benchmark tau2-bench-retail) — one sub-directory per run named
    ``run{i}_h-<harness>_s-<sim>_m-<model>`` — and return
    [{**plan_item, "summary": summary_dict, "records": records}, ...].

    Raise ValueError if the plan is invalid, if any run stopped early (budget), or if the runs do not cover the
    IDENTICAL set of (task_id, trial) pairs (compare the sets from the logs, not only the summaries)."""
    plan = plan or build_ofat_plan()
    problems = validate_ofat_plan(plan)
    if problems:
        raise ValueError(f"invalid OFAT plan: {problems}")

    results, reference_pairs = [], None
    for i, item in enumerate(plan):
        out_dir = out_root / f"run{i}_h-{item['harness']}_s-{item['simulator']}_m-{item['model']}"
        summary = run_eval("tau2-bench-retail", task_ids_file, n_trials, budget_per_run, out_dir,
                           harness=item["harness"], simulator=item["simulator"], model=item["model"])
        if summary["stopped_early"]:
            raise ValueError(f"{item['run']} hit the budget cap — the attribution would not be causal")
        records = read_jsonl(out_dir / "results.jsonl")
        pairs = {(r["task_id"], r["trial"]) for r in records}
        if reference_pairs is None:
            reference_pairs = pairs
        elif pairs != reference_pairs:
            raise ValueError(f"{item['run']} covers a different (task_id, trial) set than the earlier runs")
        results.append({**item, "summary": summary, "records": records})
    return results


def attribution_table(results: list[dict], reference: dict) -> list[dict]:
    """Rows (keys = OFAT_COLUMNS) for the 4 runs, then 3 summary rows whose ``run`` is
    "Gap (Run 3 - Run 0)", "Reference (GV)" and "Replication residual (Ref - Run 3)".

    Per run: trials, passes, pass_1 = passes / trials (round 4); for Run i>0 delta_passes = passes_i - passes_{i-1},
    delta_pass_1 = delta_passes / trials (round 4) and attribution = DELTA_NAMES[changed_factor]; Run 0 leaves the
    delta columns empty. The Gap row carries delta_passes = passes_3 - passes_0 (+ delta_pass_1).
    The Reference row carries reference["passes"], reference["trials"], reference["pass_1"].
    The residual row carries delta_passes = reference passes - passes_3 (+ delta_pass_1).
    Raise AssertionError if sum(run deltas) != gap (integers!) or if the trials/task_set differ from the reference.
    """
    runs = []
    for res in results:
        passes, trials = score(res["records"])
        runs.append({"run": res["run"], "harness": res["harness"], "simulator": res["simulator"],
                     "model": res["model"], "changed_factor": res["changed_factor"],
                     "task_set_sha256": res["summary"]["task_set_sha256"], "trials": trials, "passes": passes})
    for res, row in zip(results, runs):
        if row["task_set_sha256"] != reference["task_set_sha256"]:
            raise AssertionError(f"{row['run']} uses a different task set than the reference")
        if row["trials"] != reference["trials"]:
            raise AssertionError(f"{row['run']} has {row['trials']} trials, reference has {reference['trials']}")

    rows = []
    for i, row in enumerate(runs):
        out = dict(row)
        out["pass_1"] = round(row["passes"] / row["trials"], 4)
        if i == 0:
            out["delta_passes"], out["delta_pass_1"], out["attribution"] = "", "", ""
        else:
            delta = row["passes"] - runs[i - 1]["passes"]
            out["delta_passes"] = delta
            out["delta_pass_1"] = round(delta / row["trials"], 4)
            out["attribution"] = DELTA_NAMES[row["changed_factor"]]
        rows.append(out)

    gap = runs[-1]["passes"] - runs[0]["passes"]
    if sum(r["delta_passes"] for r in rows[1:]) != gap:
        raise AssertionError("run deltas do not add up to the gap")

    trials = runs[0]["trials"]
    rows.append({"run": "Gap (Run 3 - Run 0)", "harness": "", "simulator": "", "model": "",
                 "changed_factor": "", "task_set_sha256": runs[0]["task_set_sha256"], "trials": trials,
                 "passes": "", "pass_1": "", "delta_passes": gap, "delta_pass_1": round(gap / trials, 4),
                 "attribution": ""})
    ref_cfg = reference.get("config", {})
    rows.append({"run": "Reference (GV)", "harness": ref_cfg.get("harness", ""),
                 "simulator": ref_cfg.get("simulator", ""), "model": ref_cfg.get("model", ""),
                 "changed_factor": "", "task_set_sha256": reference["task_set_sha256"],
                 "trials": reference["trials"], "passes": reference["passes"],
                 "pass_1": reference["pass_1"], "delta_passes": "", "delta_pass_1": "", "attribution": ""})
    residual = reference["passes"] - runs[-1]["passes"]
    rows.append({"run": "Replication residual (Ref - Run 3)", "harness": "", "simulator": "", "model": "",
                 "changed_factor": "", "task_set_sha256": "", "trials": "", "passes": "", "pass_1": "",
                 "delta_passes": residual, "delta_pass_1": round(residual / trials, 4), "attribution": ""})
    return rows


def plot_waterfall(rows: list[dict], path: Path) -> None:
    """Waterfall: Run 0 total bar, one floating bar per Δ (blue = gain, red = loss), Run 3 total bar,
    dashed line at the reference score. Values are pass^1 in [0, 1]."""
    runs = [r for r in rows if r["run"].startswith("Run")]
    ref = next(r for r in rows if r["run"] == "Reference (GV)")
    ink, ink2, grid, gain, loss, total = "#191919", "#666666", "#e6e6e6", "#257de0", "#ec4647", "#8a8a8a"
    labels, bottoms, heights, colors, texts = [], [], [], [], []
    labels.append("Run 0\n(Local)")
    bottoms.append(0)
    heights.append(runs[0]["pass_1"])
    colors.append(total)
    texts.append(f"{runs[0]['pass_1']:.2f}")
    level = runs[0]["passes"]
    trials = runs[0]["trials"]
    for r in runs[1:]:
        d = r["delta_passes"]
        start = level / trials
        level += d
        labels.append(r["attribution"].replace("Δ_", "Δ "))
        bottoms.append(min(start, level / trials))
        heights.append(abs(d) / trials)
        colors.append(gain if d >= 0 else loss)
        texts.append(f"{d / trials:+.2f}")
    labels.append("Run 3\n(Ref)")
    bottoms.append(0)
    heights.append(runs[-1]["pass_1"])
    colors.append(total)
    texts.append(f"{runs[-1]['pass_1']:.2f}")

    fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=150)
    x = range(len(labels))
    ax.bar(x, heights, bottom=bottoms, color=colors, width=0.55, edgecolor="white", linewidth=2)
    for i, (b, h, t) in enumerate(zip(bottoms, heights, texts)):
        ax.text(i, b + h + 0.015, t, ha="center", va="bottom", fontsize=9, color=ink)
    lv = runs[0]["pass_1"]
    for i, r in enumerate(runs[1:], start=1):
        ax.plot([i - 1 + 0.275, i - 0.275], [lv, lv], color=ink2, linewidth=0.8)
        lv = r["pass_1"]
    ax.plot([len(runs) - 1 + 0.275, len(runs) - 0.275], [lv, lv], color=ink2, linewidth=0.8)
    ax.axhline(ref["pass_1"], color=ink2, linestyle="--", linewidth=1)
    ax.text(-0.4, ref["pass_1"] + 0.012, f"GV reference {ref['pass_1']:.2f}", ha="left", va="bottom",
            fontsize=8, color=ink2)
    ax.set_xticks(list(x), labels, fontsize=9, color=ink)
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("pass^1 (same task ids, final attempts)", fontsize=9, color=ink2)
    ax.set_title("OFAT gap attribution — tau2-bench-lite retail", fontsize=11, color=ink, loc="left")
    ax.yaxis.grid(True, color=grid, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(grid)
    from matplotlib.patches import Patch
    handles = [Patch(color=total, label="absolute score"), Patch(color=gain, label="gain (Δ > 0)")]
    if any(r["delta_passes"] < 0 for r in runs[1:]):
        handles.append(Patch(color=loss, label="loss (Δ < 0)"))
    ax.legend(handles=handles, frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.14),
              ncol=len(handles))
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def commentary(rows: list[dict]) -> str:
    """One technical paragraph (English or Vietnamese) that MUST state:
      * Run 0 and Run 3 pass^1 and the total gap in percentage points;
      * every Δ with its sign and its share of the gap (in %);
      * the LARGEST layer (by |Δ|) and that fixing it is priority #1;
      * the replication residual vs the GV reference.
    The grader checks that the largest layer's name (Harness / Simulator / Model) appears in the sentence that
    contains "priority #1"."""
    runs = [r for r in rows if r["run"].startswith("Run")]
    gap = next(r for r in rows if r["run"] == "Gap (Run 3 - Run 0)")["delta_passes"]
    ref = next(r for r in rows if r["run"] == "Reference (GV)")
    residual = next(r for r in rows if r["run"] == "Replication residual (Ref - Run 3)")["delta_passes"]
    trials = runs[0]["trials"]
    deltas = [(DELTA_NAMES[r["changed_factor"]], r["delta_passes"]) for r in runs[1:]]
    largest_name, largest_delta = max(deltas, key=lambda kv: abs(kv[1]))
    largest = next(name for name, delta_name in DELTA_NAMES.items() if delta_name == largest_name).capitalize()
    shares = ", ".join(f"{name} {d:+d} passes ({(d / gap * 100):.1f}% của gap)" if gap
                       else f"{name} {d:+d} passes" for name, d in deltas)
    return (
        f"OFAT trên cùng bộ task ({trials} trial): Run 0 (Local) đạt pass^1 {runs[0]['pass_1']:.4f} "
        f"và Run 3 (Ref) đạt {runs[-1]['pass_1']:.4f}, tổng gap {gap:+d} passes "
        f"({gap / trials * 100:+.1f} percentage points). Từng layer: {shares}. "
        f"Layer lớn nhất là {largest} (|Δ| = {abs(largest_delta)} passes), nên sửa layer {largest} là priority #1. "
        f"Residual tái lập so với GV reference: {residual:+d} passes (reference {ref['passes']}/{ref['trials']}, "
        f"pass^1 {ref['pass_1']:.4f})."
    )


def run_block2(n_trials: int = 2, budget_per_run: float = 15.0) -> dict:
    task_file = SLICES / "retail_dev_task_ids.json"
    reference = json.loads((SLICES / "reference_score.json").read_text())
    results = run_ofat(task_file, n_trials, budget_per_run, RUNS / "ofat")
    rows = attribution_table(results, reference)
    write_csv(REPORTS / "ofat_attribution.csv", rows, OFAT_COLUMNS)
    plot_waterfall(rows, REPORTS / "waterfall_gap.png")
    text = commentary(rows)
    (REPORTS / "ofat_commentary.md").write_text(text + "\n", encoding="utf-8")
    return {"rows": rows, "commentary": text}
