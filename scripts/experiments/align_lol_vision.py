"""Align BoxAgent screen-summary timings with a macOS Metal trace for the live LoL PID."""

import argparse
import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from pathlib import Path
from statistics import median
from typing import TypedDict

from boxagent.infrastructure.perception.summary_timing import (
    ScreenSummaryTiming,
    parse_summary_timing,
)

# Legend order and colors are shared by the two plot panels.
PHASES = {
    "capture": ("Capture", "#4da6d8"),
    "preprocess": ("Preprocess", "#d6a33a"),
    "prefill": ("Prefill to first token", "#7d69bb"),
    "decode": ("Decode", "#d16b72"),
}


@dataclass(frozen=True)
class Interval:
    start: float
    end: float

    def overlap(self, other: "Interval") -> float:
        return max(0.0, min(self.end, other.end) - max(self.start, other.start))

    def contains(self, other: "Interval") -> bool:
        return self.start <= other.start < other.end <= self.end


@dataclass(frozen=True)
class MetalWindow:
    interval: Interval
    frames: int
    max_interval_ms: float

    @property
    def fps(self) -> float:
        return self.frames / (self.interval.end - self.interval.start)


class FrameStats(TypedDict):
    windows: int
    windows_above_25_ms: int
    weighted_fps: float | None
    max_interval_ms: float | None


def read_records(path: Path) -> Iterable[object]:
    text = path.read_text()
    # Apple's live stream can pretty-print consecutive objects even with --json.
    decoder = json.JSONDecoder()
    nonspace = re.compile(r"\S")
    offset = 0
    while match := nonspace.search(text, offset):
        record, offset = decoder.raw_decode(text, match.start())
        if isinstance(record, list):
            yield from record
        else:
            yield record


def metal_interval(row: dict[str, object]) -> Interval | None:
    start, end = row.get("Start Date"), row.get("End Date")
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        left, right = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if left.tzinfo is not None and right.tzinfo is not None:
            interval = Interval(left.timestamp(), right.timestamp())
            if interval.end - interval.start >= .75:
                return interval
    except (ValueError, OSError, OverflowError):
        pass
    return None


def metal_windows(records: Iterable[object], pid: int) -> list[MetalWindow]:
    layers: dict[int | str, dict[Interval, MetalWindow]] = {}
    for item in records:
        if not isinstance(item, dict) or item.get("PID") != pid:
            continue
        for index, layer in enumerate(item.get("Layers", [])):
            windows = layers.setdefault(layer.get("Layer ID", index), {})
            for row in layer.get("Stats Timeline", [layer.get("Performance Stats")]):
                if not isinstance(row, dict) or (interval := metal_interval(row)) is None:
                    continue
                onscreen = row.get("Frame-On-Glass Interval Stats", {})
                if onscreen.get("Count", 0) < 5:
                    continue
                frames = row.get("Presented Frame Stats", {}).get("Frame Count")
                longest = onscreen.get("Max (ms)")
                if (
                    type(frames) is int and frames > 0
                    and isinstance(longest, (float, int)) and longest > 0 and math.isfinite(longest)
                ):
                    windows[interval] = MetalWindow(interval, frames, float(longest))
    # Limit the analysis to the main presenting layer to avoid double-counted windows.
    dominant = max(layers.values(), key=lambda layer: sum(w.frames for w in layer.values()),
                   default={})
    return sorted(dominant.values(), key=lambda window: window.interval.start)


def phase_intervals(cycles: list[ScreenSummaryTiming]) -> dict[str, list[Interval]]:
    phases: dict[str, list[Interval]] = {phase: [] for phase in PHASES}
    for cycle in cycles:
        capture = Interval(cycle["started_at"], cycle["capture_ended_at"])
        phases["capture"].append(capture)
        preprocess = cycle["preprocess_ended_at"]
        if preprocess is not None:
            phases["preprocess"].append(Interval(capture.end, preprocess))
        for span in cycle["generation"]:
            first = span["first_output_at"]
            if first is not None:
                phases["prefill"].append(Interval(span["started_at"], first))
                phases["decode"].append(Interval(first, span["ended_at"]))
    return phases


def frame_stats(windows: list[MetalWindow]) -> FrameStats:
    duration = sum(window.interval.end - window.interval.start for window in windows)
    return {
        "windows": len(windows),
        "windows_above_25_ms": sum(window.max_interval_ms > 25 for window in windows),
        "weighted_fps": round(sum(window.frames for window in windows) / duration, 2)
        if duration else None,
        "max_interval_ms": max((window.max_interval_ms for window in windows), default=None),
    }


def compare(
    frames: list[MetalWindow], cycles: list[ScreenSummaryTiming],
    phases: dict[str, list[Interval]],
) -> dict[str, object]:
    active = [Interval(cycle["started_at"], cycle["ended_at"]) for cycle in cycles]
    by_phase = {}
    for stage, intervals in phases.items():
        durations = [(item.end - item.start) * 1000 for item in intervals]
        by_phase[stage] = {
            "spans": len(intervals),
            "median_wall_time_ms": round(median(durations), 1) if durations else None,
            "touching": frame_stats([
                window for window in frames if any(
                    phase.overlap(window.interval) > 0 for phase in intervals
                )
            ]),
            "fully_contained": frame_stats([
                window for window in frames if any(
                    phase.contains(window.interval) for phase in intervals
                )
            ]),
        }
    return {
        "cycles": len(cycles),
        "metal_windows": len(frames),
        "whole_summary_touching": frame_stats([
            window for window in frames if any(item.overlap(window.interval) for item in active)
        ]),
        "idle": frame_stats([
            window for window in frames
            if all(item.overlap(window.interval) == 0 for item in active)
        ]),
        "phases": by_phase,
        "method": (
            "Touching groups can share a Metal window. Only fully contained windows isolate "
            "one timed phase at Metal's reporting resolution. Long-frame counts count windows "
            "containing any visible interval above 25 ms."
        ),
    }


def plot(
    path: Path, frames: list[MetalWindow], phases: dict[str, list[Interval]],
) -> None:
    pyplot = import_module("matplotlib.pyplot")
    pyplot.switch_backend("Agg")
    patches = import_module("matplotlib.patches")
    figure, panels = pyplot.subplots(2, 1, sharex=True, figsize=(13, 6), layout="constrained")
    figure.suptitle("LoL frame pacing during screen summary stages", weight="bold", y=1.05)
    start = frames[0].interval.start
    end = max(window.interval.end for window in frames)
    for panel in panels:
        panel.set_xlim(0, end - start)
        panel.grid(axis="y", alpha=.25)
        for name, intervals in phases.items():
            for item in intervals:
                panel.axvspan(
                    item.start - start, item.end - start, color=PHASES[name][1], alpha=.28,
                )
    for panel, values in zip(
        panels, ([window.fps for window in frames], [w.max_interval_ms for w in frames]),
        strict=True,
    ):
        panel.hlines(values, [w.interval.start - start for w in frames],
                     [w.interval.end - start for w in frames], color="#1d3852")
    panels[0].set_ylabel("Presented FPS")
    panels[1].set_ylabel("Max visible frame\ninterval per bucket (ms)")
    panels[1].set_xlabel("Seconds from start of Metal telemetry")
    panels[1].axhline(25, linestyle="--", color="#b74143", alpha=.8)
    panels[0].legend(handles=[
        patches.Patch(color=color, alpha=.45, label=label) for label, color in PHASES.values()
    ], ncols=4, loc="lower center", bbox_to_anchor=(.5, 1), frameon=False)
    figure.savefig(path, dpi=175, bbox_inches="tight")
    pyplot.close(figure)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timing", type=Path, help="BoxAgent screen-summary-timing.jsonl")
    parser.add_argument("metal", type=Path, help="Metal overview JSON or live NDJSON")
    parser.add_argument("--pid", required=True, type=int, help="actual LoL game process PID")
    parser.add_argument("--out", required=True, type=Path, help="output directory")
    parser.add_argument("--plot", action="store_true", help="export a PNG (requires matplotlib)")
    args = parser.parse_args()
    frames = metal_windows(read_records(args.metal), args.pid)
    if not frames:
        parser.error("the trace has no usable frame windows for this PID")
    # Keep only cycles that intersect the captured frame timeline.
    trace = Interval(frames[0].interval.start, max(window.interval.end for window in frames))
    cycles = [
        cycle for row in read_records(args.timing)
        if (cycle := parse_summary_timing(row)) is not None
        and trace.overlap(Interval(cycle["started_at"], cycle["ended_at"])) > 0
    ]
    if not cycles:
        parser.error("no instrumented summaries overlap the trace")
    phases = phase_intervals(cycles)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "vision-phase-comparison.json").write_text(
        json.dumps(compare(frames, cycles, phases), indent=2) + "\n",
    )
    if args.plot:
        plot(args.out / "lol-vision-frame-pacing.png", frames, phases)


if __name__ == "__main__":
    main()
