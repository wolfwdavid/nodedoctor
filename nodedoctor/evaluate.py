"""Does triage recover planted faulty nodes? Writes results/fleet_eval.json.

For each scenario and seed: generate a synthetic fleet, write it to disk, load
it through the real triage path, and score rankings against the planted nodes.

Rankers:
  triage_6h / triage_24h   nodedoctor's ranking with that lookback window
  failed_job_count         baseline: rank by number of failed jobs on the node
  hardware_only            baseline: rank by summed finding severity, ignoring jobs

Scenarios:
  mild_noise            the generator's defaults
  loud_harmless_noise   plus healthy nodes that emit warning-level hardware
                        errors every hour but never fail a job because of it
"""
import json
import statistics
import tempfile
from pathlib import Path

from . import fleetgen
from .triage import load_fleet, rank

SCENARIOS = {"mild_noise": {}, "loud_harmless_noise": {"p_loud_noise": 0.1}}
LOOKBACKS_H = (6, 24)
KS = (5, 10)


def _orders(findings, jobs):
    """{ranker name: [node, ...] best suspect first}"""
    orders = {}
    for h in LOOKBACKS_H:
        rows = rank(findings, jobs, h * fleetgen.HOUR)
        orders[f"triage_{h}h"] = [r["node"] for r in rows]
    orders["failed_job_count"] = [r["node"] for r in sorted(rows, key=lambda r: (-r["failed_jobs"], r["node"]))]
    orders["hardware_only"] = [r["node"] for r in sorted(rows, key=lambda r: (-r["hardware_weight"], r["node"]))]
    return orders


def evaluate(seeds, ks=KS, **gen_args):
    per_seed = []
    for seed in seeds:
        snapshots, jobs, truth = fleetgen.generate(seed, **gen_args)
        with tempfile.TemporaryDirectory() as tmp:
            fleetgen.write_fleet(tmp, snapshots, jobs, truth)
            findings, jobs = load_fleet(tmp)
        entry = {"seed": seed, "planted": truth, "n_nodes": len(snapshots), "n_jobs": len(jobs),
                 "failed_jobs": sum(j["state"] == "FAILED" for j in jobs), "rankers": {}}
        for name, order in _orders(findings, jobs).items():
            metrics = {}
            for k in ks:
                hits = sum(n in truth for n in order[:k])
                metrics[f"precision@{k}"] = hits / k
                metrics[f"recall@{k}"] = hits / len(truth)
            found = set(order[:len(truth)])
            entry["rankers"][name] = {**metrics, "top": order[:max(ks)],
                                      "missed_modes": sorted(truth[n] for n in truth if n not in found)}
        per_seed.append(entry)

    summary = {}
    for name in per_seed[0]["rankers"]:
        summary[name] = {}
        for metric in [f"{m}@{k}" for k in ks for m in ("precision", "recall")]:
            values = [e["rankers"][name][metric] for e in per_seed]
            summary[name][metric] = {"mean": round(statistics.mean(values), 4), "min": min(values),
                                     "max": max(values)}
        missed = [m for e in per_seed for m in e["rankers"][name]["missed_modes"]]
        summary[name]["missed_by_mode"] = {m: missed.count(m) for m in fleetgen.P_FAIL}
    planted_modes = [m for e in per_seed for m in e["planted"].values()]
    return {"planted_per_mode_total": {m: planted_modes.count(m) for m in fleetgen.P_FAIL},
            "summary": summary, "per_seed": per_seed}


def main(n_seeds=10, out="results/fleet_eval.json"):
    result = {
        "config": {"seeds": list(range(n_seeds)), "lookbacks_hours": LOOKBACKS_H, "scenarios": SCENARIOS,
                   "p_fail_by_mode": fleetgen.P_FAIL, "p_software_fail": fleetgen.P_SOFTWARE_FAIL,
                   "p_benign_noise": fleetgen.P_BENIGN_NOISE},
        "scenarios": {name: evaluate(range(n_seeds), **args) for name, args in SCENARIOS.items()},
    }
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(result, indent=1))
    for scenario, r in result["scenarios"].items():
        for name, s in r["summary"].items():
            print(f"{scenario:20} {name:17}", {k: v["mean"] for k, v in s.items() if k != "missed_by_mode"})
    print("wrote", out)
