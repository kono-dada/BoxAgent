import runpy
from pathlib import Path

SAMPLER = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/experiments/capture_game_performance.py")
)


def test_resource_summary_omits_partial_tree_footprint_and_reused_pid_counters(
    tmp_path: Path,
) -> None:
    def sample(
        elapsed: float, start_id: int, writes: int, *, add_unknown_process: bool = False,
    ) -> object:
        processes = [{
            "pid": 1, "ppid": 0, "role": "boxagent", "rss_kib": 1024, "cpu_pct": 2.0,
            "usage": {"footprint_bytes": 2**21, "start_id": start_id, "disk_written_bytes": writes,
                      "interrupt_wakeups": 10 + writes, "package_idle_wakeups": 5 + writes},
        }]
        if add_unknown_process:
            processes.append({
                "pid": 2, "ppid": 1, "role": "engine", "rss_kib": 1024, "cpu_pct": None,
            })
        return SAMPLER["Sample"](0, elapsed, processes, {}, [], [], 0, False, 200, 0.4)

    power_path = tmp_path / "power.txt"
    power_path.write_text(
        "*** Sampled system activity (Mon Dec  7 15:41:53 2026 +0800) (1005.60ms elapsed) ***\n"
        "**** Processor usage ****\nCPU Power: 100 mW\nGPU Power: 200 mW\n"
        "**** GPU usage ****\nGPU Power: 202 mW\n"
        "*** Sampled system activity (Mon Dec  7 15:41:54 2026 +0800) (1012.25ms elapsed) ***\n"
        "**** Processor usage ****\nCPU Power: 300 mW\n"
    )
    report = SAMPLER["benchmark_summary"]([
        sample(0, 10, 80),
        sample(1, 10, 180),
        sample(2, 20, 1080, add_unknown_process=True),
    ], power_path)
    resources = report["process_resource_medians"]
    assert resources["boxagent_tree"]["footprint_mib"] == 2.0
    assert resources["boxagent_tree"]["disk_written_bytes_per_sec"] == 100.0
    assert resources["boxagent_tree"]["interrupt_wakeups_per_sec"] == 100.0
    assert "footprint_mib" not in resources["engine"]
    assert report["input_activity_detected"]
    assert report["identified_process_samples"] == 4
    assert report["resource_process_samples"] == 3
    assert report["system_power_mw"] == {
        "CPU": {"samples": 2, "median": 200.0}, "GPU": {"samples": 1, "median": 200.0},
    }
