"""Writes the fixture trees next to this file. Run: uv run python fixtures/build_fixtures.py

These trees are hand-built, not recorded from real hardware. File names, file
formats and message formats follow the kernel docs/sources cited in
nodedoctor/collectors.py; the values are invented to represent one failure
mode per tree.

PCI directory names use '_' where sysfs has ':' (0000_3b_00.0 for
0000:3b:00.0) because Windows file names cannot contain ':'. The collector
treats the directory name as an opaque id, so nothing depends on it.
"""
import shutil
from pathlib import Path

HERE = Path(__file__).parent

# Names as printed by drivers/pci/pcie/aer.c (v6.6).
COR = ["RxErr", "BadTLP", "BadDLLP", "Rollover", "Timeout", "NonFatalErr", "CorrIntErr", "HeaderOF"]
UNCOR = ["Undefined", "DLP", "SDES", "TLP", "FCP", "CmpltTO", "CmpltAbrt", "UnxCmplt", "RxOF", "MalfTLP",
         "ECRC", "UnsupReq", "ACSViol", "UncorrIntErr", "BlockedTLP", "AtomicOpBlocked", "TLPBlockedErr",
         "PoisonTLPBlocked"]
PCI = {  # dev: (vendor, class)
    "0000_3a_00.0": ("0x8086", "0x060400"),  # root port
    "0000_3b_00.0": ("0x10de", "0x030200"),  # GPU
    "0000_5e_00.0": ("0x10de", "0x030200"),  # GPU
    "0000_86_00.0": ("0x15b3", "0x020700"),  # InfiniBand HCA
}
DIMM_LABELS = ["CPU_SrcID#0_Ha#0_Chan#0_DIMM#0", "CPU_SrcID#0_Ha#0_Chan#1_DIMM#0"]
IB_COUNTERS = ["symbol_error", "link_error_recovery", "link_downed", "port_rcv_errors",
               "port_rcv_remote_physical_errors", "local_link_integrity_errors",
               "excessive_buffer_overrun_errors", "port_xmit_discards", "VL15_dropped"]
BOOT_LOG = [
    (0.000000, "Linux version 6.6.0 (fixture)"),
    (4.812345, "EDAC MC0: Giving out device to module fixture_edac controller Fixture#0"),
    (9.100000, "pcieport 0000:3a:00.0: AER: enabled with IRQ 120"),
]


def aer_file(names, total, counts):
    lines = [f"{n} {counts.get(n, 0)}" for n in names]
    return "\n".join(lines + [f"{total} {sum(counts.values())}"])


def build(name, aer=None, ce=None, ib=None, temp=52000, throttle=(0, 0), log=()):
    """aer: {dev: {"correctable"|"nonfatal"|"fatal": {name: n}}}; ce: per-DIMM CE counts."""
    root = HERE / name
    shutil.rmtree(root, ignore_errors=True)

    def w(rel, text):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}\n", newline="\n")

    w("etc/hostname", f"fixture-{name}")
    w("proc/uptime", "864000.00 13800000.00")
    w("proc/sys/kernel/osrelease", "6.6.0-fixture")
    for dev, (vendor, cls) in PCI.items():
        d = (aer or {}).get(dev, {})
        base = f"sys/bus/pci/devices/{dev}"
        w(f"{base}/vendor", vendor)
        w(f"{base}/class", cls)
        w(f"{base}/aer_dev_correctable", aer_file(COR, "TOTAL_ERR_COR", d.get("correctable", {})))
        w(f"{base}/aer_dev_nonfatal", aer_file(UNCOR, "TOTAL_ERR_NONFATAL", d.get("nonfatal", {})))
        w(f"{base}/aer_dev_fatal", aer_file(UNCOR, "TOTAL_ERR_FATAL", d.get("fatal", {})))

    ce = ce or [0, 0]
    mc = "sys/devices/system/edac/mc/mc0"
    for f, v in (("ce_count", sum(ce)), ("ue_count", 0), ("ce_noinfo_count", 0), ("ue_noinfo_count", 0)):
        w(f"{mc}/{f}", v)
    for i, label in enumerate(DIMM_LABELS):
        w(f"{mc}/dimm{i}/dimm_label", label)
        w(f"{mc}/dimm{i}/dimm_ce_count", ce[i])
        w(f"{mc}/dimm{i}/dimm_ue_count", 0)

    port = "sys/class/infiniband/mlx5_0/ports/1"
    w(f"{port}/state", "4: ACTIVE")
    w(f"{port}/phys_state", "5: LinkUp")
    for c in IB_COUNTERS:
        w(f"{port}/counters/{c}", (ib or {}).get(c, 0))

    zone = "sys/class/thermal/thermal_zone0"
    w(f"{zone}/type", "x86_pkg_temp")
    w(f"{zone}/temp", temp)
    for i, (kind, trip) in enumerate((("passive", 95000), ("critical", 105000))):
        w(f"{zone}/trip_point_{i}_type", kind)
        w(f"{zone}/trip_point_{i}_temp", trip)
    for cpu in (0, 1):
        t = f"sys/devices/system/cpu/cpu{cpu}/thermal_throttle"
        w(f"{t}/core_throttle_count", throttle[cpu])
        w(f"{t}/package_throttle_count", sum(throttle))

    w("var/log/dmesg", "\n".join(f"[{ts:12.6f}] {text}" for ts, text in BOOT_LOG + list(log)))


CE_LINE = ("EDAC MC0: 1 CE memory read error on CPU_SrcID#0_Ha#0_Chan#1_DIMM#0 "
           "(channel:1 slot:0 page:0x1f2e3d offset:0x40 grain:32 syndrome:0x0)")

build("healthy", aer={"0000_3a_00.0": {"correctable": {"RxErr": 2}}}, ib={"symbol_error": 3})
build("ib_flap", aer={"0000_3a_00.0": {"correctable": {"RxErr": 2}}},
      ib={"symbol_error": 48211, "link_error_recovery": 9, "link_downed": 14, "port_rcv_errors": 913})
build("ce_storm", ce=[0, 48213], log=[
    (861200.100000, CE_LINE),
    (861200.100500, "mce: [Hardware Error]: Machine check events logged"),
    (861203.400000, CE_LINE),
])
build("pcie_fatal_gpu", aer={"0000_3b_00.0": {"fatal": {"MalfTLP": 1}, "correctable": {"BadTLP": 37}}}, log=[
    (862010.250000, "pcieport 0000:3a:00.0: AER: Uncorrected (Fatal) error received: 0000:3b:00.0"),
    (862010.250100, "nvidia 0000:3b:00.0: AER: PCIe Bus Error: severity=Uncorrected (Fatal), "
                    "type=Transaction Layer, (Receiver ID)"),
    (862010.250200, "nvidia 0000:3b:00.0: AER:   device [10de:0000] error status/mask=00040000/00000000"),
    (862010.250300, "nvidia 0000:3b:00.0: AER:    [18] MalfTLP                (First)"),
])
build("xid79_gpu_off_bus", log=[
    (863500.000000, "NVRM: GPU at 0000:5e:00: GPU-00000000-0000-0000-0000-000000000000"),
    (863500.000100, "NVRM: Xid (0000:5e:00): 79, GPU has fallen off the bus."),
])
build("thermal_throttle", temp=96000, throttle=(311, 287), log=[
    (863900.000000, "CPU0: Core temperature is above threshold, cpu clock is throttled (total events = 311)"),
    (863900.000010, "CPU1: Core temperature is above threshold, cpu clock is throttled (total events = 287)"),
    (863900.000020, "CPU0: Package temperature is above threshold, cpu clock is throttled (total events = 598)"),
])
print("built fixtures in", HERE)
