import pytest
from conftest import NOW

from nodedoctor.classify import classify


def weighted(findings):
    return [f for f in findings if f.severity != "info"]


def test_healthy_node_has_only_info_findings(snap):
    findings = classify(snap("healthy"))
    assert weighted(findings) == []
    assert {f.action for f in findings} == {"ignore"}


@pytest.mark.parametrize("fixture, component, severity, action, evidence_part", [
    ("ib_flap", "infiniband", "critical", "drain", "/sys/class/infiniband/mlx5_0/ports/1/counters link_downed"),
    ("ce_storm", "memory", "critical", "replace_part", "/sys/devices/system/edac/mc/mc0 ce_count"),
    ("pcie_fatal_gpu", "pci", "critical", "drain", "aer_dev_fatal MalfTLP"),
    ("xid79_gpu_off_bus", "gpu", "critical", "drain", "NVRM: Xid (0000:5e:00): 79"),
    ("thermal_throttle", "thermal", "warning", "watch", "/sys/class/thermal/thermal_zone0/temp: 96000"),
])
def test_each_failure_mode_is_classified(snap, fixture, component, severity, action, evidence_part):
    top = classify(snap(fixture))[0]  # sorted most severe first
    assert (top.component, top.severity, top.action) == (component, severity, action)
    assert any(evidence_part in line for line in top.evidence), top.evidence


def test_ce_storm_names_the_dimm(snap):
    top = classify(snap("ce_storm"))[0]
    assert top.subject == "CPU_SrcID#0_Ha#0_Chan#1_DIMM#0"
    assert "48213 correctable memory errors (storm)" in top.summary


def test_fatal_pcie_on_gpu_mentions_nvidia_and_log_line_is_separate_finding(snap):
    findings = classify(snap("pcie_fatal_gpu"))
    counter = next(f for f in findings if "fatal PCIe errors" in f.summary)
    assert "NVIDIA device" in counter.summary
    log = next(f for f in findings if "AER log messages" in f.summary)
    assert log.severity == "critical" and log.subject == "0000:3b:00.0"
    # the 37 correctable errors on the same device stay below the watch threshold
    assert any(f.severity == "info" and "correctable" in f.summary for f in findings)


def test_thermal_fixture_reports_zone_counters_and_log(snap):
    summaries = [f.summary for f in classify(snap("thermal_throttle"))]
    assert any("96.0 C" in s and "passive" in s for s in summaries)
    assert any("598 CPU thermal throttle events" in s for s in summaries)  # 311 + 287
    assert any("thermal throttle log messages" in s for s in summaries)


def test_delta_between_two_snapshots(snap):
    before, after = snap("healthy", NOW - 3600), snap("ib_flap", NOW)
    top = classify(after, before)[0]
    assert top.summary == "link on mlx5_0/1 went down 14 times (flapping)"
    assert "/sys/class/infiniband/mlx5_0/ports/1/counters link_downed: 0 -> 14" in top.evidence
    assert "/sys/class/infiniband/mlx5_0/ports/1/counters symbol_error: 3 -> 48211" in top.evidence
    assert (top.start, top.end) == (NOW - 3600, NOW)
    # the root port's 2 old correctable errors did not change, so they are not reported again
    assert not any(f.component == "pci" for f in classify(after, before))


@pytest.mark.parametrize("fixture", ["ib_flap", "ce_storm", "pcie_fatal_gpu", "xid79_gpu_off_bus"])
def test_unchanged_counters_and_old_log_lines_are_not_reported_again(snap, fixture):
    later = snap(fixture, NOW + 3600)
    later["uptime"] += 3600
    assert classify(later, snap(fixture, NOW)) == []


def test_log_event_time_is_boot_plus_timestamp(snap):
    top = classify(snap("xid79_gpu_off_bus"))[0]
    assert top.start == top.end == pytest.approx(NOW - 864000 + 863500.0001)


def test_reboot_between_snapshots_counts_from_boot(snap):
    before, after = snap("ib_flap", NOW - 900000), snap("ib_flap", NOW)  # booted after `before`
    top = classify(after, before)[0]
    assert top.severity == "critical" and top.start == NOW - 864000


def test_memory_thresholds_and_uncorrectable(snap):
    s = snap("healthy")
    mc = s["edac"]["mc0"]
    mc["ce_count"] = mc["dimms"]["dimm0"]["ce_count"] = 12
    (f,) = [f for f in classify(s) if f.component == "memory"]
    assert (f.severity, f.action) == ("warning", "watch")

    mc["ue_count"] = mc["dimms"]["dimm0"]["ue_count"] = 1
    top = classify(s)[0]
    assert (top.severity, top.action, top.subject) == ("critical", "replace_part", "CPU_SrcID#0_Ha#0_Chan#0_DIMM#0")


def test_ib_port_not_active_and_single_link_down(snap):
    s = snap("healthy")
    s["infiniband"]["mlx5_0/1"]["counters"]["link_downed"] = 1
    (f,) = weighted(classify(s))
    assert (f.severity, f.action) == ("warning", "watch")

    s["infiniband"]["mlx5_0/1"]["state"] = "DOWN"
    top = classify(s)[0]
    assert (top.severity, top.action, top.summary) == ("critical", "drain", "port mlx5_0/1 is DOWN")


def test_critical_trip_point_drains(snap):
    s = snap("healthy")
    s["thermal"]["zones"]["thermal_zone0"]["temp"] = 106000
    top = classify(s)[0]
    assert (top.component, top.severity, top.action) == ("thermal", "critical", "drain")


def test_xid_table_application_fault_and_unknown_code(snap):
    s = snap("healthy")
    s["klog"]["events"] = [
        {"ts": 5.0, "kind": "xid", "text": "NVRM: Xid (0000:3b:00): 13, Graphics Exception", "dev": "0000:3b:00",
         "code": "13"},
        {"ts": 6.0, "kind": "xid", "text": "NVRM: Xid (0000:3b:00): 999, x", "dev": "0000:3b:00", "code": "999"},
    ]
    by_code = {f.summary.split()[1]: f for f in classify(s) if f.component == "gpu"}
    assert (by_code["13"].severity, by_code["13"].action) == ("info", "ignore")
    assert (by_code["999"].severity, by_code["999"].action) == ("warning", "watch")
    assert "not in this tool's table" in by_code["999"].summary
