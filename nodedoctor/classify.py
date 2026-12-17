"""Rule-based classifier: snapshot (+ optional earlier snapshot) -> findings.

Counters in sysfs are cumulative since boot (or since a manual reset), so the
interesting number is the increase between two snapshots. With no earlier
snapshot, or after a reboot, the increase is measured from boot.

The thresholds in T are operating choices made for this project, not vendor
or kernel numbers. The Xid table is taken from NVIDIA's Xid catalog:
https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html
The catalog gives a description and an "in-operation action" per code; mapping
that action onto ignore/watch/drain/replace_part is this project's choice.
"""
from dataclasses import dataclass

SEVERITY_WEIGHT = {"info": 0, "warning": 1, "critical": 3}

T = {
    "aer_correctable_watch": 100,   # correctable AER errors per window
    "ce_watch": 10,                 # correctable memory errors per window
    "ce_storm": 1000,
    "ib_link_downed_flap": 3,       # link_downed increments per window
    "ib_error_watch": 100,          # symbol_error / port_rcv_errors per window
}

# code: (NVIDIA description, NVIDIA in-operation action, severity, action)
XID = {
    13: ("Graphics Engine Exception", "RESTART_APP", "info", "ignore"),
    31: ("GPU memory page fault", "RESTART_APP", "info", "ignore"),
    48: ("Double Bit ECC Error", "WORKFLOW_XID_DBE", "critical", "drain"),
    63: ("GPU memory remapping event", "RESET_GPU_DEFERRED", "warning", "watch"),
    64: ("GPU memory remapping failure", "RESET_GPU", "critical", "drain"),
    79: ("GPU has fallen off the bus", "CONTACT_SUPPORT", "critical", "drain"),
    92: ("High single-bit ECC error rate", "IGNORE", "warning", "watch"),
    94: ("Contained memory error", "RESTART_APP", "warning", "watch"),
    95: ("Uncontained memory error", "RESET_GPU", "critical", "drain"),
    119: ("GSP RPC Timeout", "RESET_GPU", "critical", "drain"),
}

AER_KINDS = [  # (snapshot key, total line, sysfs file)
    ("fatal", "TOTAL_ERR_FATAL", "aer_dev_fatal"),
    ("nonfatal", "TOTAL_ERR_NONFATAL", "aer_dev_nonfatal"),
    ("correctable", "TOTAL_ERR_COR", "aer_dev_correctable"),
]
AER_LOG_RULE = {
    "Uncorrected (Fatal)": ("critical", "drain"),
    "Uncorrected (Non-Fatal)": ("warning", "watch"),
    "Corrected": ("info", "ignore"),
}


@dataclass
class Finding:
    component: str      # pci | memory | infiniband | thermal | gpu | cpu
    subject: str        # device, DIMM, port, ...
    severity: str       # info | warning | critical
    action: str         # ignore | watch | drain | replace_part
    summary: str
    evidence: list      # the counter changes / log lines that triggered the rule
    start: float        # wall-clock window in which the errors happened
    end: float


def _delta(cur, prev):
    """Increase of a cumulative counter; a missing or larger old value means 'since reset'."""
    cur = cur or 0
    return cur - prev if prev is not None and prev <= cur else cur


def _get(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def classify(cur, prev=None):
    t1 = cur["collected_at"]
    boot = t1 - cur["uptime"] if cur.get("uptime") else None
    if prev is not None and boot is not None and boot > prev["collected_at"]:
        prev = None  # rebooted in between: counters and the log restarted
    t0 = prev["collected_at"] if prev else (boot if boot is not None else t1)
    out = []

    def add(component, subject, severity, action, summary, evidence, start=t0, end=t1):
        out.append(Finding(component, subject, severity, action, summary, evidence, start, end))

    def change(path, name, new, old):
        return f"{path} {name}: {old if old is not None else 'n/a'} -> {new}"

    # --- PCIe AER counters --------------------------------------------------
    for dev, d in cur["pci_aer"].items():
        nvidia = " (NVIDIA device, vendor 0x10de)" if d.get("vendor") == "0x10de" else ""
        for kind, total, fname in AER_KINDS:
            old = _get(prev, "pci_aer", dev, kind) or {}
            n = _delta(d[kind].get(total), old.get(total))
            if n <= 0:
                continue
            path = f"/sys/bus/pci/devices/{dev}/{fname}"
            ev = [change(path, k, v, old.get(k)) for k, v in d[kind].items() if _delta(v, old.get(k)) > 0]
            if kind == "fatal":
                sev, act, what = "critical", "drain", "fatal PCIe errors"
            elif kind == "nonfatal":
                sev, act, what = "warning", "watch", "uncorrectable non-fatal PCIe errors"
            elif n >= T["aer_correctable_watch"]:
                sev, act, what = "warning", "watch", "correctable PCIe errors (elevated)"
            else:
                sev, act, what = "info", "ignore", "correctable PCIe errors"
            add("pci", dev, sev, act, f"{n} {what} reported by {dev}{nvidia}", ev)

    # --- EDAC memory errors -------------------------------------------------
    for mc, d in cur["edac"].items():
        base = f"/sys/devices/system/edac/mc/{mc}"
        old = _get(prev, "edac", mc) or {}
        for kind, name in (("ue", "uncorrectable"), ("ce", "correctable")):
            n = _delta(d.get(f"{kind}_count"), old.get(f"{kind}_count"))
            if n <= 0:
                continue
            ev = [change(base, f"{kind}_count", d[f"{kind}_count"], old.get(f"{kind}_count"))]
            worst, worst_n = None, 0
            for dimm, dd in d["dimms"].items():
                od = _get(old, "dimms", dimm, f"{kind}_count")
                dn = _delta(dd.get(f"{kind}_count"), od)
                if dn > 0:
                    ev.append(change(f"{base}/{dimm}", f"dimm_{kind}_count ({dd.get('label')})",
                                     dd[f"{kind}_count"], od))
                if dn > worst_n:
                    worst, worst_n = dd.get("label") or dimm, dn
            subject = worst or mc
            if kind == "ue":
                sev, act = "critical", "replace_part"
            elif n >= T["ce_storm"]:
                sev, act = "critical", "replace_part"
            elif n >= T["ce_watch"]:
                sev, act = "warning", "watch"
            else:
                sev, act = "info", "ignore"
            storm = " (storm)" if kind == "ce" and n >= T["ce_storm"] else ""
            add("memory", subject, sev, act, f"{n} {name} memory errors{storm} on {subject}", ev)

    # --- InfiniBand ports ---------------------------------------------------
    for port, d in cur["infiniband"].items():
        dev, _, num = port.partition("/")
        base = f"/sys/class/infiniband/{dev}/ports/{num}"
        if d.get("state") and d["state"] != "ACTIVE":
            add("infiniband", port, "critical", "drain", f"port {port} is {d['state']}",
                [f"{base}/state: {d['state']}", f"{base}/phys_state: {d.get('phys_state')}"], t1, t1)
        old = _get(prev, "infiniband", port, "counters") or {}
        c = d["counters"]
        inc = {k: _delta(c.get(k), old.get(k)) for k in
               ("link_downed", "link_error_recovery", "symbol_error", "port_rcv_errors",
                "local_link_integrity_errors")}
        ev = [change(f"{base}/counters", k, c.get(k), old.get(k)) for k, n in inc.items() if n > 0]
        if inc["link_downed"] >= T["ib_link_downed_flap"]:
            add("infiniband", port, "critical", "drain",
                f"link on {port} went down {inc['link_downed']} times (flapping)", ev)
        elif (inc["link_downed"] or inc["link_error_recovery"] or inc["local_link_integrity_errors"]
              or max(inc["symbol_error"], inc["port_rcv_errors"]) >= T["ib_error_watch"]):
            add("infiniband", port, "warning", "watch",
                f"link errors on {port}; check cable and transceiver", ev)
        elif ev:
            add("infiniband", port, "info", "ignore", f"low link error counts on {port}", ev)

    # --- Thermal ------------------------------------------------------------
    for zone, d in cur["thermal"]["zones"].items():
        base = f"/sys/class/thermal/{zone}"
        over = [t for t in d["trips"] if d["temp"] is not None and t["temp"] > 0 and d["temp"] >= t["temp"]]
        if over:
            hottest = max(over, key=lambda t: t["temp"])
            critical = any(t["type"] == "critical" for t in over)
            add("thermal", f"{zone} ({d['type']})", "critical" if critical else "warning",
                "drain" if critical else "watch",
                f"{zone} at {d['temp'] / 1000:.1f} C, at or above its {hottest['type']} trip point",
                [f"{base}/temp: {d['temp']}", f"{base} trip {hottest['type']}: {hottest['temp']}"], t1, t1)
    ev, total = [], 0
    for cpu, d in cur["thermal"]["throttle"].items():
        name = "core_throttle_count"  # package_throttle_count repeats on every CPU of a package
        old = _get(prev, "thermal", "throttle", cpu, name)
        n = _delta(d.get(name), old)
        if n > 0:
            total += n
            ev.append(change(f"/sys/devices/system/cpu/{cpu}/thermal_throttle", name, d[name], old))
    if ev:
        add("thermal", "cpu", "warning", "watch", f"{total} CPU thermal throttle events", ev[:8])

    # --- Kernel log events (only those newer than the earlier snapshot) -----
    groups = {}
    for e in cur["klog"]["events"]:
        wall = boot + e["ts"] if boot is not None else t1
        if prev is None or wall > prev["collected_at"]:
            key = (e["kind"], e.get("dev"), e.get("code") or e.get("severity") or e.get("type"))
            groups.setdefault(key, []).append((wall, e["text"]))
    for (kind, dev, detail), events in groups.items():
        n, ev = len(events), [text for _, text in events[:3]]
        span = (events[0][0], events[-1][0])
        if kind == "xid":
            desc, nv_action, sev, act = XID.get(int(detail), ("not in this tool's table", "n/a", "warning", "watch"))
            add("gpu", dev, sev, act, f"Xid {detail} x{n} on GPU {dev}: {desc} "
                f"(NVIDIA in-operation action: {nv_action})", ev, *span)
        elif kind == "aer":
            sev, act = AER_LOG_RULE[detail]
            add("pci", dev, sev, act, f"{n} AER log messages, severity {detail}, for {dev}", ev, *span)
        elif kind == "mce":
            add("cpu", "mce", "warning", "watch", f"{n} machine-check [Hardware Error] log lines", ev, *span)
        elif kind == "edac" and detail == "UE":
            add("memory", dev, "critical", "replace_part", f"{n} uncorrectable memory error log lines on {dev}",
                ev, *span)
        elif kind == "throttle":
            add("thermal", "cpu", "warning", "watch", f"{n} CPU thermal throttle log messages ({dev})", ev, *span)

    out.sort(key=lambda f: -SEVERITY_WEIGHT[f.severity])
    return out
