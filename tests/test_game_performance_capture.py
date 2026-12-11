"""Checks for the opt-in macOS sampler's timestamp and privacy boundaries."""

import json
import runpy
from pathlib import Path

CAPTURE = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/experiments/capture_game_performance.py")
)
ALIGN = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/experiments/align_lol_vision.py")
)


def test_process_roles_use_parent_chain_and_omit_arguments() -> None:
    app = "/Applications/BoxAgent Dev.app/Contents/MacOS/BoxAgent"
    lol = "/Applications/League of Legends.app/Contents/LoL"
    game = f"{lol}/Game/LeagueofLegends.app/Contents/MacOS/LeagueofLegends"
    launcher = f"{lol}/League of Legends.app/Contents/MacOS/LeagueClientUx"
    wake = f"{app.rsplit("/", 1)[0]}/BoxAgentWakeListener"
    output = "\n".join(
        [
            f"10 1 60000 00:02.10 {app}",
            "20 10 55000 00:00.02 /opt/python -m boxagent.entrypoints.engine",
            "30 20 880000 00:00.55 /opt/python -m boxagent.infrastructure.perception."
            "window_summary_worker /private/auth-token",
            f"40 1 10 00:00.10 /opt/python unrelated {app}",
            "50 1 99 00:10.00 /Applications/ChatGPT.app/Contents/Resources/codex app-server",
            "60 1 320000 03:08.10 game-with-argv-overwritten",
            f"61 1 20000 00:01.00 {launcher}",
            f"70 10 12000 00:11.00 {wake} coco",
        ]
    )
    read = CAPTURE["parse_processes"]
    select = CAPTURE["process_sample"]
    executables = CAPTURE["parse_executables"](f"60 {game}\n61 {launcher}\n70 {wake}\n")
    records = select(
        read(output, executables=executables),
        read(output.replace("00:00.55", "00:00.25"), executables=executables),
        1.0,
    )
    assert {row["pid"]: row["role"] for row in records} == {
        10: "boxagent",
        20: "engine",
        30: "vision_worker",
        60: "lol_game",
        61: "riot_client",
        70: "wake_listener",
    }
    assert records[2]["cpu_pct"] == 30.0
    assert "auth-token" not in json.dumps(records)


def test_event_capture_skips_history_and_keeps_only_timing_and_flags(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text('{"type":"context.loading","occurred_at":1}\n', encoding="utf-8")
    tail = CAPTURE["EventTail"](log)
    payload = {
        "type": "context.reading",
        "occurred_at": 2,
        "state": {"context_enabled": True, "context_text": "private chat"},
    }
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload))
    assert tail.read() == ([], 0, False)
    with log.open("a", encoding="utf-8") as stream:
        stream.write('\n{"type":"message.final","text":"private message"}\n')
    assert tail.read() == (
        [{"type": "context.reading", "occurred_at": 2.0, "state": {"context_enabled": True}}],
        2,
        False,
    )
    assert tail.read() == ([], 0, False)


def test_metal_alignment_keeps_partial_buckets_out_of_phase_only_counts(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    def row(second: int) -> dict[str, object]:
        return {
            "Start Date": datetime.fromtimestamp(second, UTC).isoformat(),
            "End Date": datetime.fromtimestamp(second + 1, UTC).isoformat(),
            "Frame-On-Glass Interval Stats": {"Count": 40, "Max (ms)": 34.0},
            "Presented Frame Stats": {"Frame Count": 41},
        }

    main = {"Layer ID": 9, "Stats Timeline": [row(n) for n in range(100, 107)]}
    extra = {"Layer ID": 10, "Stats Timeline": [row(100)]}
    path = tmp_path / "metal.jsonl"
    path.write_text("\n".join(json.dumps(record, indent=2) for record in (
        {"PID": 9, "Layers": [main, extra]},
        {"PID": 9, "Layers": [main, extra]},
        {"PID": 10, "Layers": [main]},
    )))
    frames = ALIGN["metal_windows"](ALIGN["read_records"](path), 9)
    cycles = [ALIGN["parse_summary_timing"]({
        "started_at": 101.1, "capture_ended_at": 101.5, "preprocess_ended_at": 102.0,
        "ended_at": 105.1, "generation": [
            {"started_at": 102.3, "first_output_at": 104.0, "ended_at": 105.0},
        ],
    })]
    phases = ALIGN["phase_intervals"](cycles)
    report = ALIGN["compare"](frames, cycles, phases)
    assert report["metal_windows"] == 7
    assert report["idle"]["windows"] == 2
    assert report["phases"]["capture"]["touching"]["windows"] == 1
    assert report["phases"]["preprocess"]["touching"]["windows"] == 1
    assert report["phases"]["capture"]["fully_contained"]["windows"] == 0
    assert report["phases"]["prefill"]["fully_contained"]["windows"] == 1
    assert report["phases"]["decode"]["fully_contained"]["windows_above_25_ms"] == 1
