"""Fleet triage: rank nodes by how well their hardware findings explain job failures.

Layout read from disk:
  <fleet>/snapshots/<node>/<anything>.json   snapshots as written by `collect`
  <fleet>/jobs.json                          [{"job_id", "nodes": [...], "end_time", "state"}]

A failed job is "explained" by a node when that node has a warning/critical
finding whose time window overlaps the `lookback` seconds before the failure.
A node's score is the sum, over the failed jobs it was part of, of the weight
of the strongest such finding (warning 1, critical 3).
"""
import json
from pathlib import Path

from .classify import SEVERITY_WEIGHT, classify


def load_snapshots(fleet_dir):
    """{node: [snapshots sorted by time]}"""
    out = {}
    for node_dir in sorted(Path(fleet_dir, "snapshots").iterdir()):
        snaps = [json.loads(p.read_text()) for p in node_dir.glob("*.json")]
        out[node_dir.name] = sorted(snaps, key=lambda s: s["collected_at"])
    return out


def node_findings(snaps):
    """Findings over a node's snapshot series (first one alone, then pairwise deltas)."""
    out = []
    for i, snap in enumerate(snaps):
        out += [f for f in classify(snap, snaps[i - 1] if i else None) if SEVERITY_WEIGHT[f.severity]]
    return out


def rank(findings_by_node, jobs, lookback=6 * 3600):
    """Return rows sorted best-suspect first."""
    rows = []
    for node, findings in findings_by_node.items():
        failed = [j for j in jobs if j["state"] == "FAILED" and node in j["nodes"]]
        score, explained, used = 0, 0, {}
        for job in failed:
            t = job["end_time"]
            near = [f for f in findings if f.start <= t and f.end >= t - lookback]
            if near:
                best = max(near, key=lambda f: SEVERITY_WEIGHT[f.severity])
                score += SEVERITY_WEIGHT[best.severity]
                explained += 1
                used[best.summary] = best
        rows.append({
            "node": node,
            "score": score,
            "failed_jobs": len(failed),
            "explained_jobs": explained,
            "hardware_weight": sum(SEVERITY_WEIGHT[f.severity] for f in findings),
            "findings": [{"severity": f.severity, "action": f.action, "summary": f.summary,
                          "evidence": f.evidence} for f in used.values()],
        })
    rows.sort(key=lambda r: (-r["score"], -r["failed_jobs"], r["node"]))
    return rows


def load_fleet(fleet_dir):
    """(findings per node, jobs) for a fleet directory."""
    jobs = json.loads(Path(fleet_dir, "jobs.json").read_text())
    return {node: node_findings(snaps) for node, snaps in load_snapshots(fleet_dir).items()}, jobs


def triage(fleet_dir, lookback=6 * 3600):
    return rank(*load_fleet(fleet_dir), lookback)
