from conftest import FIXTURES

from nodedoctor import collectors as c


def test_pci_aer_parses_counts_and_ids():
    healthy = c.collect_pci_aer(FIXTURES / "healthy")
    assert len(healthy) == 4
    assert healthy["0000_3a_00.0"]["correctable"]["RxErr"] == 2
    assert healthy["0000_3a_00.0"]["correctable"]["TOTAL_ERR_COR"] == 2

    gpu = c.collect_pci_aer(FIXTURES / "pcie_fatal_gpu")["0000_3b_00.0"]
    assert (gpu["vendor"], gpu["class"]) == ("0x10de", "0x030200")
    assert gpu["fatal"]["MalfTLP"] == 1 and gpu["fatal"]["TOTAL_ERR_FATAL"] == 1
    assert gpu["nonfatal"]["TOTAL_ERR_NONFATAL"] == 0


def test_pci_devices_without_aer_are_skipped(tmp_path):
    dev = tmp_path / "sys/bus/pci/devices/0000_00_1f.0"
    dev.mkdir(parents=True)
    (dev / "vendor").write_text("0x8086\n")
    assert c.collect_pci_aer(tmp_path) == {}


def test_edac_counts_and_dimm_labels():
    mc = c.collect_edac(FIXTURES / "ce_storm")["mc0"]
    assert mc["ce_count"] == 48213 and mc["ue_count"] == 0
    assert mc["dimms"]["dimm1"] == {"label": "CPU_SrcID#0_Ha#0_Chan#1_DIMM#0", "ce_count": 48213, "ue_count": 0}
    assert mc["dimms"]["dimm0"]["ce_count"] == 0


def test_infiniband_state_and_counters():
    port = c.collect_infiniband(FIXTURES / "ib_flap")["mlx5_0/1"]
    assert port["state"] == "ACTIVE" and port["phys_state"] == "LinkUp"
    assert port["counters"]["link_downed"] == 14
    assert port["counters"]["symbol_error"] == 48211
    assert port["counters"]["port_rcv_errors"] == 913


def test_thermal_zones_trips_and_throttle_counts():
    t = c.collect_thermal(FIXTURES / "thermal_throttle")
    zone = t["zones"]["thermal_zone0"]
    assert zone["type"] == "x86_pkg_temp" and zone["temp"] == 96000
    assert zone["trips"] == [{"type": "passive", "temp": 95000}, {"type": "critical", "temp": 105000}]
    assert t["throttle"]["cpu0"] == {"core_throttle_count": 311, "package_throttle_count": 598}


def test_klog_healthy_has_no_hardware_events():
    k = c.collect_klog(FIXTURES / "healthy")
    assert k["source"] == "var/log/dmesg" and k["lines"] == 3 and k["events"] == []


def test_klog_xid():
    (e,) = c.collect_klog(FIXTURES / "xid79_gpu_off_bus")["events"]
    assert (e["kind"], e["code"], e["dev"]) == ("xid", "79", "0000:5e:00")
    assert e["ts"] == 863500.0001


def test_klog_xid_accepts_pci_prefix(tmp_path):
    (tmp_path / "var/log").mkdir(parents=True)
    (tmp_path / "var/log/dmesg").write_text("[  10.000000] NVRM: Xid (PCI:0000:3b:00): 48, pid=1, DBE\n")
    (e,) = c.collect_klog(tmp_path)["events"]
    assert (e["code"], e["dev"]) == ("48", "0000:3b:00")


def test_klog_aer_mce_edac_throttle():
    (aer,) = c.collect_klog(FIXTURES / "pcie_fatal_gpu")["events"]
    assert (aer["kind"], aer["dev"], aer["severity"]) == ("aer", "0000:3b:00.0", "Uncorrected (Fatal)")

    kinds = [e["kind"] for e in c.collect_klog(FIXTURES / "ce_storm")["events"]]
    assert kinds == ["edac", "mce", "edac"]

    throttle = c.collect_klog(FIXTURES / "thermal_throttle")["events"]
    assert [e["dev"] for e in throttle] == ["Core", "Core", "Package"]


def test_collect_on_empty_root_does_not_crash(tmp_path):
    snap = c.collect(tmp_path, node="empty", now=1.0)
    assert snap["node"] == "empty" and snap["uptime"] is None
    assert snap["pci_aer"] == {} and snap["edac"] == {} and snap["infiniband"] == {}
    assert snap["thermal"] == {"zones": {}, "throttle": {}}
    assert snap["klog"]["source"] is None
    assert c.summarize(snap)["pci_aer_devices"] == 0


def test_collect_reads_hostname_and_uptime(snap):
    s = snap("healthy")
    assert s["node"] == "fixture-healthy" and s["uptime"] == 864000.0
