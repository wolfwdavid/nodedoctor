"""Synthetic fleet with planted hardware faults, for evaluating triage.

Everything here is made up: node counts, fault behaviour, failure
probabilities. Snapshots use the same schema the collectors produce.

Planted fault modes (two nodes each by default) start at a random onset and
then keep producing errors; jobs touching the node after onset fail with the
probability in P_FAIL. Three kinds of noise make the problem non-trivial:
  - any job can fail for non-hardware reasons (P_SOFTWARE_FAIL)
  - multi-node jobs drag innocent nodes into hardware-caused failures
  - some healthy nodes carry benign warning-level hardware noise, and two
    healthy nodes get a burst of failed single-node jobs (a broken user job)
  - optionally (p_loud_noise) some healthy nodes emit warning-level errors
    every hour for the whole period without ever failing a job because of it
"""
import copy
import json
import random
from pathlib import Path

HOUR = 3600
T0 = 1_750_000_000  # arbitrary fixed epoch so runs are reproducible
GPUS = ["0000:3b:00.0", "0000:5e:00.0", "0000:86:00.0", "0000:af:00.0"]
P_FAIL = {"ib_flap": 0.8, "ce_storm": 0.5, "pcie_fatal": 0.8, "xid79": 0.9, "thermal": 0.3}
P_SOFTWARE_FAIL = 0.06
P_BENIGN_NOISE = 0.3


def _base(node, uptime):
    aer = lambda: {"vendor": "0x10de", "class": "0x030200",
                   "correctable": {"RxErr": 0, "BadTLP": 0, "TOTAL_ERR_COR": 0},
                   "nonfatal": {"TOTAL_ERR_NONFATAL": 0},
                   "fatal": {"MalfTLP": 0, "TOTAL_ERR_FATAL": 0}}
    return {
        "node": node, "collected_at": T0, "uptime": uptime, "kernel": "synthetic",
        "pci_aer": {g: aer() for g in GPUS},
        "edac": {"mc0": {"ce_count": 0, "ue_count": 0, "ce_noinfo_count": 0, "ue_noinfo_count": 0,
                         "dimms": {f"dimm{i}": {"label": f"CPU_SrcID#0_Ha#0_Chan#{i}_DIMM#0",
                                                "ce_count": 0, "ue_count": 0} for i in range(4)}}},
        "infiniband": {"mlx5_0/1": {"state": "ACTIVE", "phys_state": "LinkUp", "counters": {
            "symbol_error": 0, "link_error_recovery": 0, "link_downed": 0, "port_rcv_errors": 0,
            "local_link_integrity_errors": 0}}},
        "thermal": {"zones": {"thermal_zone0": {"type": "x86_pkg_temp", "temp": 55000, "trips": [
            {"type": "passive", "temp": 95000}, {"type": "critical", "temp": 105000}]}},
            "throttle": {"cpu0": {"core_throttle_count": 0, "package_throttle_count": 0}}},
        "klog": {"source": "dev/kmsg", "error": None, "lines": 0, "events": []},
    }


def _apply(snap, rng, kind, t):
    """Mutate a node's cumulative state for one error burst of `kind` at wall time t."""
    ib = snap["infiniband"]["mlx5_0/1"]["counters"]
    mc = snap["edac"]["mc0"]
    boot = T0 - snap["uptime"]

    def log(kind_, text, **fields):
        snap["klog"]["events"].append({"ts": t - boot, "kind": kind_, "text": text, **fields})

    def ce(n):
        mc["ce_count"] += n
        mc["dimms"]["dimm2"]["ce_count"] += n

    if kind == "ib_flap":
        ib["link_downed"] += rng.randint(1, 3)
        ib["symbol_error"] += rng.randint(50, 500)
        ib["link_error_recovery"] += rng.randint(0, 2)
    elif kind == "ib_blip":
        ib["link_downed"] += 1
    elif kind == "ib_symbols":
        ib["symbol_error"] += rng.randint(100, 1000)
    elif kind == "ce_storm":
        ce(rng.randint(300, 2000))
    elif kind == "ce_few":
        ce(rng.randint(10, 40))
    elif kind == "aer_correctable":
        n = rng.randint(100, 300)
        cor = snap["pci_aer"][GPUS[1]]["correctable"]
        cor["RxErr"] += n
        cor["TOTAL_ERR_COR"] += n
    elif kind == "pcie_fatal":
        fatal = snap["pci_aer"][GPUS[0]]["fatal"]
        fatal["MalfTLP"] += 1
        fatal["TOTAL_ERR_FATAL"] += 1
        log("aer", f"nvidia {GPUS[0]}: AER: PCIe Bus Error: severity=Uncorrected (Fatal), "
            "type=Transaction Layer, (Receiver ID)", dev=GPUS[0], severity="Uncorrected (Fatal)")
    elif kind == "xid79":
        log("xid", f"NVRM: Xid ({GPUS[2][:-2]}): 79, GPU has fallen off the bus.", dev=GPUS[2][:-2], code="79")
    elif kind == "xid_app":
        log("xid", f"NVRM: Xid ({GPUS[3][:-2]}): 13, Graphics Exception", dev=GPUS[3][:-2], code="13")
    elif kind == "thermal":
        snap["thermal"]["throttle"]["cpu0"]["core_throttle_count"] += rng.randint(5, 50)
        log("throttle", "CPU0: Core temperature is above threshold, cpu clock is throttled", dev="Core")


def generate(seed, n_nodes=80, n_faulty=10, hours=48, interval_h=6, n_jobs=600, p_loud_noise=0.0):
    """Return (snapshots {node: [snap, ...]}, jobs [...], truth {node: mode})."""
    rng = random.Random(seed)
    nodes = [f"node{i:03d}" for i in range(n_nodes)]
    end = T0 + hours * HOUR
    modes = list(P_FAIL)
    truth = {n: modes[i % len(modes)] for i, n in enumerate(rng.sample(nodes, n_faulty))}
    onset = {n: T0 + rng.uniform(4, hours - 12) * HOUR for n in truth}

    snapshots = {}
    for node in nodes:
        state = _base(node, uptime=rng.uniform(1, 30) * 24 * HOUR)
        events = []  # (time, kind)
        if node in truth:
            t = onset[node]
            events.append((t, truth[node]))
            while truth[node] != "xid79" and (t := t + rng.uniform(0.5, 1.5) * HOUR) < end:
                if truth[node] != "pcie_fatal" or rng.random() < 0.3:
                    events.append((t, truth[node]))
        elif p_loud_noise and rng.random() < p_loud_noise:
            kind, t = rng.choice(["ce_few", "ib_symbols", "aer_correctable"]), float(T0)
            while (t := t + rng.uniform(0.5, 1.5) * HOUR) < end:
                events.append((t, kind))
        elif rng.random() < P_BENIGN_NOISE:
            kind = rng.choice(["ce_few", "ib_blip", "xid_app", "aer_correctable"])
            events += [(rng.uniform(T0, end), kind) for _ in range(rng.randint(1, 2))]
        events.sort()
        series = []
        for t_snap in range(T0, end + 1, interval_h * HOUR):
            while events and events[0][0] <= t_snap:
                t, kind = events.pop(0)
                _apply(state, rng, kind, t)
            snap = copy.deepcopy(state)
            snap["collected_at"] = t_snap
            snap["uptime"] = state["uptime"] + (t_snap - T0)
            series.append(snap)
        snapshots[node] = series

    jobs = []

    def job(members, start, stop, failed_at=None):
        jobs.append({"job_id": len(jobs) + 1, "nodes": sorted(members), "start_time": start,
                     "end_time": failed_at or stop, "state": "FAILED" if failed_at else "COMPLETED"})

    for _ in range(n_jobs):
        start = rng.uniform(T0, end - HOUR)
        stop = min(end, start + rng.uniform(0.5, 8) * HOUR)
        members = rng.sample(nodes, rng.choice([1, 1, 1, 2, 2, 4, 8]))
        bad = [n for n in members if n in truth and onset[n] < stop]
        if bad and rng.random() < max(P_FAIL[truth[n]] for n in bad):
            job(members, start, stop, rng.uniform(max(start, min(onset[n] for n in bad)), stop))
        elif rng.random() < P_SOFTWARE_FAIL:
            job(members, start, stop, rng.uniform(start, stop))
        else:
            job(members, start, stop)
    for node in rng.sample([n for n in nodes if n not in truth], 2):  # a broken user job, resubmitted
        for _ in range(6):
            start = rng.uniform(T0, end - HOUR)
            job([node], start, start + HOUR, start + rng.uniform(0.05, 1) * HOUR)
    return snapshots, jobs, truth


def write_fleet(out_dir, snapshots, jobs, truth):
    out = Path(out_dir)
    for node, series in snapshots.items():
        (out / "snapshots" / node).mkdir(parents=True, exist_ok=True)
        for snap in series:
            (out / "snapshots" / node / f"{snap['collected_at']}.json").write_text(json.dumps(snap))
    (out / "jobs.json").write_text(json.dumps(jobs, indent=1))
    (out / "truth.json").write_text(json.dumps(truth, indent=1))
