from nodedoctor import fleetgen
from nodedoctor.classify import Finding, classify
from nodedoctor.evaluate import evaluate
from nodedoctor.triage import node_findings, rank, triage

H = 3600


def finding(severity, start, end=None):
    return Finding("gpu", "dev", severity, "drain", f"{severity} finding", ["evidence"], start, end or start)


def failed(nodes, t):
    return {"job_id": t, "nodes": nodes, "end_time": t, "state": "FAILED"}


def test_node_with_finding_before_failures_outranks_bystanders():
    findings = {"a": [finding("critical", 10 * H)], "b": [], "c": []}
    jobs = [failed(["a", "b"], 11 * H), failed(["a"], 12 * H), failed(["c"], 11 * H),
            failed(["c"], 12 * H), failed(["c"], 13 * H)]
    rows = rank(findings, jobs)
    assert [r["node"] for r in rows] == ["a", "c", "b"]  # c: most failures but nothing explains them
    assert rows[0]["score"] == 6 and rows[0]["explained_jobs"] == 2
    assert rows[0]["findings"][0]["evidence"] == ["evidence"]
    assert rows[1]["score"] == 0 and rows[1]["failed_jobs"] == 3


def test_finding_outside_lookback_or_after_failure_does_not_count():
    findings = {"old": [finding("critical", 1 * H)], "late": [finding("critical", 30 * H)],
                "window": [finding("warning", 6 * H, 12 * H)]}
    jobs = [failed(["old", "late", "window"], 20 * H), failed(["window"], 11 * H)]
    rows = {r["node"]: r for r in rank(findings, jobs, lookback=6 * H)}
    assert rows["old"]["score"] == 0 and rows["late"]["score"] == 0
    assert rows["window"]["score"] == 1 and rows["window"]["explained_jobs"] == 1


def test_completed_jobs_and_severity_weights():
    findings = {"warn": [finding("warning", 9 * H)], "crit": [finding("critical", 9 * H)]}
    jobs = [failed(["warn", "crit"], 10 * H),
            {"job_id": 2, "nodes": ["warn"], "end_time": 10 * H, "state": "COMPLETED"}]
    rows = rank(findings, jobs)
    assert [(r["node"], r["score"], r["failed_jobs"]) for r in rows] == [("crit", 3, 1), ("warn", 1, 1)]


def test_generated_snapshots_match_collector_schema(snap):
    real = snap("healthy")
    snapshots, _, truth = fleetgen.generate(seed=1, n_nodes=12, n_faulty=5, n_jobs=40)
    synthetic = snapshots["node000"][0]
    assert synthetic.keys() == real.keys()
    assert synthetic["klog"].keys() == real["klog"].keys()
    assert synthetic["thermal"].keys() == real["thermal"].keys()
    assert next(iter(synthetic["edac"].values())).keys() == next(iter(real["edac"].values())).keys()
    assert next(iter(synthetic["pci_aer"].values())).keys() == next(iter(real["pci_aer"].values())).keys()
    assert sorted(truth.values()) == sorted(fleetgen.P_FAIL)  # one planted node per mode


def test_every_planted_mode_produces_a_finding_by_the_last_snapshot():
    snapshots, _, truth = fleetgen.generate(seed=2, n_nodes=12, n_faulty=5, n_jobs=40)
    for node in truth:
        series = snapshots[node]
        found = [f for i in range(1, len(series)) for f in classify(series[i], series[i - 1])
                 if f.severity != "info"]
        assert found, (node, truth[node])


def test_triage_reads_fleet_directory_and_ranks_a_planted_node_first(tmp_path):
    snapshots, jobs, truth = fleetgen.generate(seed=0)
    fleetgen.write_fleet(tmp_path, snapshots, jobs, truth)
    rows = triage(tmp_path)
    assert len(rows) == 80
    assert rows[0]["node"] in truth and rows[0]["score"] > 0
    assert rows[0]["findings"][0]["evidence"]


def test_evaluate_reports_metrics_for_all_rankers():
    result = evaluate(range(1), ks=(3,), n_nodes=20, n_faulty=5, n_jobs=120)
    assert set(result["summary"]) == {"triage_6h", "triage_24h", "failed_job_count", "hardware_only"}
    for s in result["summary"].values():
        assert 0 <= s["precision@3"]["mean"] <= 1 and 0 <= s["recall@3"]["mean"] <= 1


def test_loud_harmless_noise_gives_unplanted_nodes_warning_findings():
    snapshots, _, truth = fleetgen.generate(seed=3, n_nodes=12, n_faulty=5, n_jobs=40, p_loud_noise=1.0)
    for node, series in snapshots.items():
        if node not in truth:
            severities = {f.severity for f in node_findings(series)}
            assert severities == {"warning"}, (node, severities)
