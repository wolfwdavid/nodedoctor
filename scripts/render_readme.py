"""Rewrite the measured-results block of README.md from files in results/.

Run: uv run python scripts/render_readme.py
Every number in the README lives between the two markers and comes from here.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
BEGIN, END = "<!-- results:begin -->", "<!-- results:end -->"
LABELS = {
    "triage_6h": "nodedoctor triage, 6 h lookback",
    "triage_24h": "nodedoctor triage, 24 h lookback",
    "hardware_only": "baseline: hardware findings only (ignores jobs)",
    "failed_job_count": "baseline: failed-job count only (ignores hardware)",
}
ORDER = ["triage_6h", "triage_24h", "hardware_only", "failed_job_count"]


def load(name):
    return json.loads((ROOT / "results" / name).read_text())


def render():
    ev = load("fleet_eval.json")
    scenarios = ev["scenarios"]
    first = next(iter(scenarios.values()))
    seeds = len(ev["config"]["seeds"])
    e0 = first["per_seed"][0]
    planted = len(e0["planted"])
    failed = [e["failed_jobs"] for s in scenarios.values() for e in s["per_seed"]]

    def p10(scenario, ranker):
        return scenarios[scenario]["summary"][ranker]["precision@10"]["mean"]

    out = [
        f"**Measured on synthetic fleets** ({seeds} seeds per scenario, {e0['n_nodes']} nodes, "
        f"{planted} planted faulty nodes, {e0['n_jobs']} jobs of which {min(failed)}-{max(failed)} failed): "
        f"share of the top {planted} ranked nodes that are planted faults.",
        "",
        "| Ranking | " + " | ".join(f"{s.replace('_', ' ')}" for s in scenarios) + " |",
        "|---|" + "---:|" * len(scenarios),
    ]
    for r in ORDER:
        out.append(f"| {LABELS[r]} | " + " | ".join(f"{p10(s, r):.2f}" for s in scenarios) + " |")
    out += ["", f"With {planted} planted nodes, precision@{planted} equals recall@{planted}. "
            "Per-seed numbers, precision/recall@5 and the top-10 lists are in `results/fleet_eval.json`.", "",
            "Planted nodes missing from the top 10, by fault mode "
            f"(out of {next(iter(first['planted_per_mode_total'].values()))} planted per mode per scenario):", "",
            "| Ranking / scenario | " + " | ".join(first["planted_per_mode_total"]) + " |",
            "|---|" + "---:|" * len(first["planted_per_mode_total"])]
    for s in scenarios:
        for r in ORDER:
            missed = scenarios[s]["summary"][r]["missed_by_mode"]
            out.append(f"| {r} / {s.replace('_', ' ')} | " + " | ".join(str(v) for v in missed.values()) + " |")

    tests = re.search(r"(\d+) passed", (ROOT / "results" / "pytest.txt").read_text())
    out += ["", f"Tests: {tests.group(1)} passed (`results/pytest.txt`).", "",
            "Collectors run once inside a Linux container against its real `/sys` and `/proc` "
            "(Docker Desktop's WSL2 VM, not a server):", "",
            "| | unprivileged | `--privileged` |", "|---|---|---|"]
    un, pr = load("live_container_unprivileged.json"), load("live_container_privileged.json")
    for key in un:
        out.append(f"| {key} | {un[key]} | {pr[key]} |")
    return "\n".join(out)


readme = ROOT / "README.md"
text = readme.read_text(encoding="utf-8")
head, rest = text.split(BEGIN)
readme.write_text(f"{head}{BEGIN}\n{render()}\n{END}{rest.split(END)[1]}", encoding="utf-8", newline="\n")
print("rendered README.md")
