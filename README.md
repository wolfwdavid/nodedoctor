# nodedoctor

Linux node hardware diagnostics and fleet failure triage: read the kernel's
hardware-error interfaces, turn counters into findings with a recommended
action, and rank the nodes of a fleet by how well their hardware explains
failed jobs.

<!-- results:begin -->
**Measured on synthetic fleets** (10 seeds per scenario, 80 nodes, 10 planted faulty nodes, 612 jobs of which 88-144 failed): share of the top 10 ranked nodes that are planted faults.

| Ranking | mild noise | loud harmless noise |
|---|---:|---:|
| nodedoctor triage, 6 h lookback | 0.91 | 0.76 |
| nodedoctor triage, 24 h lookback | 0.90 | 0.84 |
| baseline: hardware findings only (ignores jobs) | 1.00 | 0.73 |
| baseline: failed-job count only (ignores hardware) | 0.61 | 0.68 |

With 10 planted nodes, precision@10 equals recall@10. Per-seed numbers, precision/recall@5 and the top-10 lists are in `results/fleet_eval.json`.

Planted nodes missing from the top 10, by fault mode (out of 20 planted per mode per scenario):

| Ranking / scenario | ib_flap | ce_storm | pcie_fatal | xid79 | thermal |
|---|---:|---:|---:|---:|---:|
| triage_6h / mild noise | 0 | 0 | 0 | 5 | 4 |
| triage_24h / mild noise | 0 | 0 | 0 | 0 | 10 |
| hardware_only / mild noise | 0 | 0 | 0 | 0 | 0 |
| failed_job_count / mild noise | 2 | 9 | 5 | 6 | 17 |
| triage_6h / loud harmless noise | 0 | 1 | 0 | 12 | 11 |
| triage_24h / loud harmless noise | 0 | 2 | 0 | 0 | 14 |
| hardware_only / loud harmless noise | 1 | 0 | 0 | 20 | 6 |
| failed_job_count / loud harmless noise | 3 | 8 | 4 | 4 | 13 |

Tests: 39 passed (`results/pytest.txt`).

Collectors run once inside a Linux container against its real `/sys` and `/proc` (Docker Desktop's WSL2 VM, not a server):

| | unprivileged | `--privileged` |
|---|---|---|
| kernel | 6.6.87.2-microsoft-standard-WSL2 | 6.6.87.2-microsoft-standard-WSL2 |
| pci_aer_devices | 0 | 0 |
| edac_memory_controllers | 0 | 0 |
| infiniband_ports | 0 | 0 |
| thermal_zones | 0 | 0 |
| cpus_with_thermal_throttle | 0 | 0 |
| uptime_read | True | True |
| klog_source | None | dev/kmsg |
| klog_error | None | None |
| klog_lines_read | 0 | 991 |
| klog_hardware_events | 0 | 0 |
<!-- results:end -->

Everything between the markers above is written by `scripts/render_readme.py`
from files in `results/`; no measurement in this README is typed by hand.

Reading the tables:

- Triage beats ranking by failed-job count in both scenarios: a failure count
  cannot tell a faulty node from the bystanders in its multi-node jobs or
  from a node that hosted a broken user job.
- Triage does **not** beat ranking by hardware findings alone when hardware
  noise is mild; there the planted nodes are simply the loudest and joining
  with jobs only loses information. It does beat it once healthy nodes emit
  frequent harmless errors, which is the situation the join is for.
- Misses are concentrated in two modes. Thermal throttling is a warning-level
  signal that fails a minority of jobs, so it sits close to the noise. The
  Xid 79 node logs one event and then keeps failing jobs; with a 6 h lookback
  the later failures fall outside the window, and a 24 h lookback recovers
  them at the cost of more thermal misses.

## What this demonstrates

- **Hardware interfaces at the file level.** Collectors read PCIe AER
  statistics, EDAC memory error counts, InfiniBand port counters and state,
  thermal zones and trip points, x86 thermal-throttle counts, and the kernel
  log (`/dev/kmsg` record format, or a saved `dmesg`). Each path and format was
  checked against kernel documentation or source (table below), not recalled.
- **Investigation turned into automation.** A finding is never a bare alarm: it
  names the device, DIMM label or port, carries the exact counter changes or
  log lines that triggered it, and maps to one of four actions
  (`ignore`, `watch`, `drain`, `replace_part`).
- **Fleet-level reasoning.** The triage command joins hardware findings with
  job failures in time, which is the question an on-call engineer actually
  has: "these jobs died; is it a node, and which one?"
- **Measured, including where it loses.** The evaluation scores the triage
  ranking against two trivial baselines on fleets with planted faults and
  reports the cases it misses.

## How it works

```
collectors.py   root path -> snapshot (JSON)        sysfs, procfs, kernel log
classify.py     snapshot [+ earlier snapshot] -> findings (severity, action, evidence)
triage.py       fleet dir of snapshots + jobs.json -> ranked suspect nodes
fleetgen.py     synthetic fleet with planted faults
evaluate.py     precision/recall of triage vs. baselines -> results/fleet_eval.json
```

**Collectors** take a root path, so the same code reads `/` on a node or a
fixture tree. A missing interface (no InfiniBand, no EDAC driver) yields an
empty section, not an error.

**Classifier.** sysfs error counters are cumulative since boot, so rules work
on the increase between two snapshots; with one snapshot, or after a reboot
(detected from uptime), the increase is taken since boot. Kernel-log
timestamps are converted to wall time with the snapshot's uptime, and events
already seen in the earlier snapshot are not reported again. Thresholds are
the `T` table at the top of `classify.py`; they are this project's choices.

**Triage.** A failed job is explained by a node if that node has a
warning/critical finding in the lookback window before the failure. Score =
sum over the node's failed jobs of the strongest such finding's weight
(warning 1, critical 3). Nodes that fail a lot with no hardware finding, and
nodes with hardware noise but no failed jobs, both score zero.

### Interfaces and where they were verified

Kernel paths were checked against the Linux v6.6 tree.

| Data | Path | Verified against |
|---|---|---|
| PCIe AER counters | `/sys/bus/pci/devices/<dev>/aer_dev_{correctable,nonfatal,fatal}` | `Documentation/ABI/testing/sysfs-bus-pci-devices-aer_stats`; line format and names from `drivers/pci/pcie/aer.c` |
| PCI ids | `/sys/bus/pci/devices/<dev>/{vendor,class}` | `Documentation/PCI/sysfs-pci.rst` |
| Memory errors | `/sys/devices/system/edac/mc/mc*/{ce_count,ue_count,ce_noinfo_count,ue_noinfo_count}`, `mc*/(dimm\|rank)*/{dimm_label,dimm_ce_count,dimm_ue_count}` | `Documentation/ABI/testing/sysfs-devices-edac` |
| InfiniBand | `/sys/class/infiniband/<device>/ports/<port>/{state,phys_state}`, `.../counters/{symbol_error,link_error_recovery,link_downed,port_rcv_errors,local_link_integrity_errors,...}` | `Documentation/ABI/stable/sysfs-class-infiniband`; `"<n>: <NAME>"` state format from `drivers/infiniband/core/sysfs.c` |
| Thermal zones | `/sys/class/thermal/thermal_zoneX/{type,temp,trip_point_Y_temp,trip_point_Y_type}` (millidegree Celsius) | `Documentation/ABI/testing/sysfs-class-thermal` |
| CPU thermal throttle | `/sys/devices/system/cpu/cpuX/thermal_throttle/{core,package}_throttle_count`, log line "temperature is above threshold, cpu clock is throttled" | `drivers/thermal/intel/therm_throt.c` (not in the ABI docs) |
| Kernel log | `/dev/kmsg` records `prio,seq,usec,flags;text` | `Documentation/ABI/testing/dev-kmsg` |
| AER log lines | `PCIe Bus Error: severity=Corrected \| Uncorrected (Non-Fatal) \| Uncorrected (Fatal)` | `Documentation/PCI/pcieaer-howto.rst`, `drivers/pci/pcie/aer.c` |
| Machine checks | `[Hardware Error]: ` prefix | `include/linux/printk.h` (`HW_ERR`), `arch/x86/kernel/cpu/mce/core.c` |
| EDAC log lines | `EDAC MC<n>: <count> CE\|UE ... on <label>` | `drivers/edac/edac_mc.c`, `drivers/edac/edac_mc.h` |
| NVIDIA Xid lines | `NVRM: Xid (<pci>): <code>, ...` | [Working with Xid errors](https://docs.nvidia.com/deploy/xid-errors/working-with-xid-errors.html) |
| Xid meanings | table `XID` in `classify.py` | [Xid catalog](https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html) |

The Xid table stores NVIDIA's description and "in-operation action" for each
code it knows (13, 31, 48, 63, 64, 79, 92, 94, 95, 119) and shows both in the
finding. Translating NVIDIA's action into `ignore/watch/drain` is this
project's mapping. Codes outside the table are reported as "not in this
tool's table" rather than guessed.

## Reproduce

Python is run through [uv](https://docs.astral.sh/uv/). No runtime dependencies; pytest is the only dev dependency.

```sh
uv sync
uv run python fixtures/build_fixtures.py             # rebuild the fixture trees
uv run pytest -v > results/pytest.txt                # tests, all against fixtures
uv run python -m nodedoctor diagnose fixtures/ib_flap
uv run python -m nodedoctor diagnose fixtures/ib_flap --prev fixtures/healthy
uv run python -m nodedoctor evaluate --seeds 10 --out results/fleet_eval.json   # several minutes
uv run python scripts/render_readme.py               # refresh the results block above

# one fleet by hand
uv run python -m nodedoctor genfleet /tmp/fleet --seed 0
uv run python -m nodedoctor triage /tmp/fleet --top 10

# on a real Linux node (Python >= 3.12, standard library only)
python -m nodedoctor collect --root / > snapshot.json
python -m nodedoctor diagnose snapshot.json --prev earlier_snapshot.json

# the live-kernel run recorded in results/ (Docker)
docker run --rm --name openai-nd-live -v "$PWD":/src:ro -w /src python:3.14-slim \
    python -m nodedoctor collect --root / --summary
```

`diagnose` exits with status 2 when any finding is critical, so it can gate a
node health check.

Example (`diagnose fixtures/xid79_gpu_off_bus`):

```
[critical] drain        gpu: Xid 79 x1 on GPU 0000:5e:00: GPU has fallen off the bus (NVIDIA in-operation action: CONTACT_SUPPORT)
                        - NVRM: Xid (0000:5e:00): 79, GPU has fallen off the bus.
```

## What is simulated / limits

- **No real failing hardware was observed.** Nothing here has been validated
  against a node that was actually broken.
- **Fixtures are hand-built.** The trees under `fixtures/` are written by
  `fixtures/build_fixtures.py`. File names and formats follow the kernel
  sources above; the values are invented, one failure mode per tree. The text
  after the Xid number in the fixture log line is hand-written.
- **PCI names in fixtures use `_` for `:`** (`0000_3b_00.0`) because the
  development host is Windows and its file names cannot contain `:`. The
  collector treats the directory name as an opaque id.
- **The fleet is synthetic and so is the evaluation.** The generator and the
  ranker were written together; the numbers show that the implementation
  recovers the signal the generator plants under the generator's noise, not
  how it would do on a real fleet. Fault behaviour, failure probabilities and
  noise rates are made up (`fleetgen.py`).
- **The second scenario was added after seeing the first.** The first
  evaluation run had only the mild-noise scenario, and the hardware-only
  baseline was at least as good as triage there. The loud-harmless-noise
  scenario was then added to test the case triage is meant for (hardware
  errors that hurt no job). Both are reported.
- **Thresholds are not vendor guidance.** The numbers in `classify.T` and the
  severity weights are reasonable-looking choices with no field data behind
  them.
- **The live run found almost nothing.** The container ran on Docker Desktop's
  WSL2 virtual machine: no AER-capable PCI devices, no EDAC, no InfiniBand, no
  thermal zones. It shows the collectors do not crash on a live kernel and
  that the `/dev/kmsg` reader works; it does not exercise the sysfs parsers
  on real data. `/dev/kmsg` was only readable with `--privileged`.
- **Not covered:** GPU-side counters that need NVML (`nvidia-smi` ECC and
  retired-page counts), IPMI/BMC sensors and SEL, SMART/NVMe health,
  `rasdaemon` records, IB extended/HW counters and switch-side counters,
  per-GPU job placement (jobs are node lists only), and any real scheduler
  integration (the job list is a JSON file shaped like scheduler accounting
  output).
- **The `/dev/kmsg` path has no unit test** (it needs a character device);
  it was exercised only by the privileged container run.
