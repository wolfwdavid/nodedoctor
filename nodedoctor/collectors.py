"""Collectors for Linux hardware-error interfaces.

Every collector takes a root path, so it can read a live node ("/") or a
fixture tree. Missing files are normal (no InfiniBand, no EDAC driver, ...):
a collector returns what it found and never raises on absence.

Paths and formats were checked against the Linux v6.6 tree:
  PCIe AER    Documentation/ABI/testing/sysfs-bus-pci-devices-aer_stats
              (format "<name> <count>" per line, last line TOTAL_ERR_*;
              drivers/pci/pcie/aer.c aer_stats_dev_attr)
  PCI ids     Documentation/PCI/sysfs-pci.rst (vendor, class)
  EDAC        Documentation/ABI/testing/sysfs-devices-edac
  InfiniBand  Documentation/ABI/stable/sysfs-class-infiniband
              (state is "<n>: <NAME>", drivers/infiniband/core/sysfs.c)
  Thermal     Documentation/ABI/testing/sysfs-class-thermal (millidegree C)
              thermal_throttle/*_count: drivers/thermal/intel/therm_throt.c
  Kernel log  Documentation/ABI/testing/dev-kmsg
"""
import os
import re
import socket
import time
from pathlib import Path


def _read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return None


def _int(path):
    try:
        return int(_read(path))
    except (TypeError, ValueError):
        return None


def _name_counts(path):
    """Parse '<name with spaces> <count>' lines into a dict."""
    out = {}
    for line in (_read(path) or "").splitlines():
        name, _, count = line.rpartition(" ")
        if name and count.isdigit():
            out[name] = int(count)
    return out


def collect_pci_aer(root):
    """AER-capable PCI devices: {dev: {vendor, class, correctable, nonfatal, fatal}}."""
    out = {}
    for dev in sorted(Path(root, "sys/bus/pci/devices").glob("*")):
        if not (dev / "aer_dev_correctable").exists():
            continue  # device has no AER capability (or kernel < 4.19)
        out[dev.name] = {
            "vendor": _read(dev / "vendor"),
            "class": _read(dev / "class"),
            "correctable": _name_counts(dev / "aer_dev_correctable"),
            "nonfatal": _name_counts(dev / "aer_dev_nonfatal"),
            "fatal": _name_counts(dev / "aer_dev_fatal"),
        }
    return out


def collect_edac(root):
    """EDAC memory controllers: {mcN: {ce_count, ue_count, ..., dimms: {...}}}."""
    out = {}
    for mc in sorted(Path(root, "sys/devices/system/edac/mc").glob("mc[0-9]*")):
        dimms = {}
        for d in sorted(list(mc.glob("dimm[0-9]*")) + list(mc.glob("rank[0-9]*"))):
            dimms[d.name] = {
                "label": _read(d / "dimm_label"),
                "ce_count": _int(d / "dimm_ce_count"),
                "ue_count": _int(d / "dimm_ue_count"),
            }
        out[mc.name] = {
            "ce_count": _int(mc / "ce_count"),
            "ue_count": _int(mc / "ue_count"),
            "ce_noinfo_count": _int(mc / "ce_noinfo_count"),
            "ue_noinfo_count": _int(mc / "ue_noinfo_count"),
            "dimms": dimms,
        }
    return out


def collect_infiniband(root):
    """IB ports: {"<device>/<port>": {state, phys_state, counters: {...}}}."""
    out = {}
    for port in sorted(Path(root, "sys/class/infiniband").glob("*/ports/*")):
        counters = {}
        for f in sorted((port / "counters").glob("*")):
            value = _int(f)
            if value is not None:
                counters[f.name] = value
        out[f"{port.parent.parent.name}/{port.name}"] = {
            # "4: ACTIVE" -> "ACTIVE"
            "state": (_read(port / "state") or "").partition(": ")[2] or None,
            "phys_state": (_read(port / "phys_state") or "").partition(": ")[2] or None,
            "counters": counters,
        }
    return out


def collect_thermal(root):
    """Thermal zones (millidegree C) and x86 per-CPU thermal throttle counts."""
    zones = {}
    for z in sorted(Path(root, "sys/class/thermal").glob("thermal_zone[0-9]*")):
        trips = []
        for t in sorted(z.glob("trip_point_*_temp")):
            temp = _int(t)
            if temp is not None:
                trips.append({"type": _read(z / t.name.replace("_temp", "_type")), "temp": temp})
        zones[z.name] = {"type": _read(z / "type"), "temp": _int(z / "temp"), "trips": trips}
    throttle = {}
    for t in sorted(Path(root, "sys/devices/system/cpu").glob("cpu[0-9]*/thermal_throttle")):
        throttle[t.parent.name] = {
            "core_throttle_count": _int(t / "core_throttle_count"),
            "package_throttle_count": _int(t / "package_throttle_count"),
        }
    return {"zones": zones, "throttle": throttle}


# Kernel log lines worth keeping. Message formats:
#   xid       "NVRM: Xid (0000:03:00): 14, Channel 00000001" - NVIDIA Xid docs,
#             https://docs.nvidia.com/deploy/xid-errors/working-with-xid-errors.html
#   aer       "0000:50:00.0: [AER: ]PCIe Bus Error: severity=Uncorrected (Fatal), ..."
#             Documentation/PCI/pcieaer-howto.rst; strings in drivers/pci/pcie/aer.c
#   mce       HW_ERR prefix "[Hardware Error]: " (include/linux/printk.h),
#             used by arch/x86/kernel/cpu/mce/core.c
#   edac      "EDAC MC0: 1 UE ... on ..." drivers/edac/edac_mc.c
#   throttle  "CPU3: Package temperature is above threshold, cpu clock is
#             throttled" drivers/thermal/intel/therm_throt.c
KLOG_PATTERNS = [
    ("xid", re.compile(r"NVRM: Xid \((?:PCI:)?(?P<dev>[0-9a-fA-F:.]+)\): (?P<code>\d+)")),
    ("aer", re.compile(r"(?P<dev>[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]): (?:AER: )?PCIe Bus Error: "
                       r"severity=(?P<severity>Corrected|Uncorrected \(Non-Fatal\)|Uncorrected \(Fatal\))")),
    ("mce", re.compile(r"\[Hardware Error\]: ")),
    ("edac", re.compile(r"EDAC (?P<dev>MC\d+): (?P<count>\d+) (?P<type>CE|UE) ")),
    ("throttle", re.compile(r"CPU\d+: (?P<dev>Core|Package) temperature is above threshold")),
]
_DMESG_LINE = re.compile(r"\[\s*(\d+\.\d+)\]\s+(.*)")


def _kmsg_records(path):
    """Yield (seconds_since_boot, text) from /dev/kmsg without blocking."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        while True:
            try:
                rec = os.read(fd, 8192).decode(errors="replace")
            except BlockingIOError:
                return  # reached the end of the ring buffer
            except BrokenPipeError:
                continue  # record was overwritten while reading; next read resyncs
            if not rec:
                return
            head, _, text = rec.partition(";")
            fields = head.split(",")  # prio,seq,usec,flags[,...]
            if len(fields) >= 3 and fields[2].isdigit():
                yield int(fields[2]) / 1e6, text.split("\n", 1)[0]
    finally:
        os.close(fd)


def _dmesg_lines(path):
    """Yield (seconds_since_boot, text) from `dmesg`-style '[ 12.345678] text' lines."""
    with open(path, errors="replace") as f:
        for line in f:
            m = _DMESG_LINE.search(line)
            if m:
                yield float(m.group(1)), m.group(2).rstrip()


def collect_klog(root):
    """Hardware-error events from the kernel log: /dev/kmsg, else a saved dmesg."""
    out = {"source": None, "error": None, "lines": 0, "events": []}
    for rel, reader in (("dev/kmsg", _kmsg_records), ("var/log/dmesg", _dmesg_lines),
                        ("var/log/kern.log", _dmesg_lines)):
        path = Path(root, rel)
        if not path.exists():
            continue
        try:
            for ts, text in reader(path):
                out["lines"] += 1
                for kind, pattern in KLOG_PATTERNS:
                    m = pattern.search(text)
                    if m:
                        out["events"].append({"ts": ts, "kind": kind, "text": text, **m.groupdict()})
                        break
        except OSError as e:  # typically EPERM on /dev/kmsg; try the next source
            out["error"] = f"{rel}: {e.strerror}"
            continue
        out["source"] = rel
        break
    return out


def collect(root="/", node=None, now=None):
    """One snapshot of a node. `uptime` lets kernel-log timestamps map to wall time."""
    uptime = (_read(Path(root, "proc/uptime")) or "").split()
    return {
        "node": node or _read(Path(root, "etc/hostname")) or socket.gethostname(),
        "collected_at": time.time() if now is None else now,
        "uptime": float(uptime[0]) if uptime else None,
        "kernel": _read(Path(root, "proc/sys/kernel/osrelease")),
        "pci_aer": collect_pci_aer(root),
        "edac": collect_edac(root),
        "infiniband": collect_infiniband(root),
        "thermal": collect_thermal(root),
        "klog": collect_klog(root),
    }


def summarize(snap):
    """What a snapshot did and did not find (used for the live-kernel run)."""
    return {
        "kernel": snap["kernel"],
        "pci_aer_devices": len(snap["pci_aer"]),
        "edac_memory_controllers": len(snap["edac"]),
        "infiniband_ports": len(snap["infiniband"]),
        "thermal_zones": len(snap["thermal"]["zones"]),
        "cpus_with_thermal_throttle": len(snap["thermal"]["throttle"]),
        "uptime_read": snap["uptime"] is not None,
        "klog_source": snap["klog"]["source"],
        "klog_error": snap["klog"]["error"],
        "klog_lines_read": snap["klog"]["lines"],
        "klog_hardware_events": len(snap["klog"]["events"]),
    }
