"""nodedoctor command line. Run `python -m nodedoctor -h`."""
import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import evaluate, fleetgen
from .classify import classify
from .collectors import collect, summarize
from .triage import triage


def _snapshot(path, node=None):
    """A snapshot from a JSON file, or collected from a root directory."""
    return json.loads(Path(path).read_text()) if Path(path).is_file() else collect(path, node=node)


def main(argv=None):
    p = argparse.ArgumentParser(prog="nodedoctor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="read hardware-error interfaces under ROOT, print a JSON snapshot")
    c.add_argument("--root", default="/")
    c.add_argument("--node")
    c.add_argument("--summary", action="store_true", help="print only what was / was not found")

    d = sub.add_parser("diagnose", help="classify a snapshot (JSON file or root dir) into findings")
    d.add_argument("current")
    d.add_argument("--prev", help="earlier snapshot (JSON file or root dir) to diff against")

    t = sub.add_parser("triage", help="rank nodes of a fleet directory by how well hardware explains failed jobs")
    t.add_argument("fleet_dir")
    t.add_argument("--lookback-hours", type=float, default=6)
    t.add_argument("--top", type=int, default=10)

    g = sub.add_parser("genfleet", help="write a synthetic fleet with planted faults")
    g.add_argument("out_dir")
    g.add_argument("--seed", type=int, default=0)

    e = sub.add_parser("evaluate", help="measure triage on synthetic fleets, write results JSON")
    e.add_argument("--seeds", type=int, default=10)
    e.add_argument("--out", default="results/fleet_eval.json")

    a = p.parse_args(argv)
    if a.cmd == "collect":
        snap = collect(a.root, node=a.node)
        json.dump(summarize(snap) if a.summary else snap, sys.stdout, indent=1)
        print()
    elif a.cmd == "diagnose":
        findings = classify(_snapshot(a.current), _snapshot(a.prev) if a.prev else None)
        for f in findings:
            print(f"[{f.severity:8}] {f.action:12} {f.component}: {f.summary}")
            for line in f.evidence:
                print(f"{'':24}- {line}")
        if not findings:
            print("no findings")
        return 2 if any(f.severity == "critical" for f in findings) else 0
    elif a.cmd == "triage":
        rows = triage(a.fleet_dir, a.lookback_hours * 3600)
        print(f"{'node':10} {'score':>5} {'failed':>6} {'explained':>9}  strongest finding")
        for r in rows[:a.top]:
            top = r["findings"][0] if r["findings"] else None
            desc = f"{top['action']}: {top['summary']}" if top else "-"
            print(f"{r['node']:10} {r['score']:>5} {r['failed_jobs']:>6} {r['explained_jobs']:>9}  {desc}")
    elif a.cmd == "genfleet":
        fleetgen.write_fleet(a.out_dir, *fleetgen.generate(a.seed))
        print("wrote", a.out_dir)
    elif a.cmd == "evaluate":
        evaluate.main(a.seeds, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
