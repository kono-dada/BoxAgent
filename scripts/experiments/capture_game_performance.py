"""Sample BoxAgent and macOS during a game, without changing app settings."""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import plistlib
import re
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from pathlib import Path
from statistics import median
from typing import NotRequired, TypedDict

ROOT = Path(__file__).resolve().parents[2]
EVENT_LIMIT = 1 << 20
CONTEXT_EVENTS = frozenset(
    {
        "context.enabled",
        "context.paused",
        "context.loading",
        "context.reading",
        "context.updated",
        "context.waiting",
        "context.stale",
        "context.error",
        "lol.companion",
        "backend.connected",
        "backend.restarting",
        "backend.reconnected",
        "voice.playback",
    }
)
STATE_KEYS = (
    "context_enabled",
    "lol_companion_enabled",
    "game_companion_enabled",
    "connection_microphone",
    "microphone_enabled",
    "speaking",
)
VM_KEYS = {
    "Pages occupied by compressor": "compressor_pages",
    "Pageins": "pageins",
    "Pageouts": "pageouts",
    "Swapins": "swapins",
    "Swapouts": "swapouts",
}
GPU_KEYS = {
    "Device Utilization %": "device_pct",
    "Renderer Utilization %": "renderer_pct",
    "Tiler Utilization %": "tiler_pct",
}
WORKER_NAMES = {
    "boxagent.entrypoints.desktop_service": "desktop_service",
    "boxagent.entrypoints.engine": "engine",
    "window_summary_worker": "vision_worker",
    "memory_write_worker": "memory_write_worker",
    "intent_worker": "intent_worker",
    "boxagent.infrastructure.memory.jev_mem.worker": "jev_worker",
    "jev_mem_worker.py": "jev_worker",
}


class ProcessUsage(TypedDict):
    footprint_bytes: int
    disk_written_bytes: int
    interrupt_wakeups: int
    package_idle_wakeups: int
    start_id: int


class ProcessSample(TypedDict):
    pid: int
    ppid: int
    role: str
    rss_kib: int
    cpu_pct: float | None
    usage: NotRequired[ProcessUsage]


class RUsageV2(ctypes.Structure):
    """Struct rusage_info_v2 from the macOS SDK sys/resource.h."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "user_time", "system_time", "package_idle_wakeups", "interrupt_wakeups",
            "pageins", "wired_size", "resident_size", "footprint_bytes", "start_id",
            "exit_abstime", "child_user_time", "child_system_time", "child_package_idle_wakeups",
            "child_interrupt_wakeups", "child_pageins", "child_elapsed_abstime", "disk_read_bytes",
            "disk_written_bytes",
        )
    ]

    footprint_bytes: int
    disk_written_bytes: int
    interrupt_wakeups: int
    package_idle_wakeups: int
    start_id: int


class MacUsage:
    def __init__(self) -> None:
        self.read = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage
        self.read.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self.read.restype = ctypes.c_int

    def sample(self, pid: int) -> ProcessUsage | None:
        usage = RUsageV2()
        if self.read(pid, 2, ctypes.byref(usage)) != 0:
            return None
        return {
            "footprint_bytes": usage.footprint_bytes,
            "disk_written_bytes": usage.disk_written_bytes,
            "interrupt_wakeups": usage.interrupt_wakeups,
            "package_idle_wakeups": usage.package_idle_wakeups, "start_id": usage.start_id,
        }


class MetricEvent(TypedDict):
    type: str
    occurred_at: float
    state: dict[str, bool | str]


class PowerSample(TypedDict):
    ending_second: float | None
    elapsed_ms: float
    cpu_mw: float | None
    gpu_mw: float | None


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    rss_kib: int
    cpu_seconds: float
    command: str
    executable: str = ""


def output(*args: str) -> bytes:
    try:
        return subprocess.run(
            args,
            capture_output=True,
            check=True,
            timeout=2,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def cpu_seconds(value: str) -> float:
    day, separator, clock = value.rpartition("-")
    seconds = 0.0
    for field in clock.split(":"):
        seconds = seconds * 60 + float(field)
    return seconds + (float(day) * 86400 if separator else 0.0)


def parse_executables(text: str) -> dict[int, str]:
    paths: dict[int, str] = {}
    for line in text.splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[0].isdigit():
            paths[int(fields[0])] = Path(fields[1]).name.casefold()
    return paths


def parse_processes(
    text: str, *, executables: Mapping[int, str] | None = None
) -> dict[int, Process]:
    rows = {}
    for line in text.splitlines():
        fields = line.split(maxsplit=4)
        if len(fields) != 5:
            continue
        pid, ppid, rss, elapsed, command = fields
        try:
            process_id = int(pid)
            executable = executables.get(process_id, "") if executables is not None else ""
            process = Process(
                process_id, int(ppid), int(rss), cpu_seconds(elapsed), command, executable
            )
        except ValueError:
            continue
        rows[process.pid] = process
    return rows


def is_boxagent(command: str) -> bool:
    # Commands can contain spaces in the executable path, but an app passed as an
    # argument follows a whitespace separator and a new absolute path.
    match = re.match(
        r"^(/.+?)/(BoxAgent(?: Dev)?|Electron)\.app/Contents/MacOS/(BoxAgent|Electron)(?:\s|$)",
        command,
    )
    return bool(
        match
        and not re.search(r"\s/", match[1])
        and (match[2] != "Electron" or re.search(r"/web/panel(?:/|\s|$)", command))
    )


def process_sample(
    rows: dict[int, Process],
    previous: dict[int, Process],
    elapsed: float,
) -> list[ProcessSample]:
    roles: dict[int, str] = {}
    roots = {pid for pid, row in rows.items() if is_boxagent(row.command)}
    for pid, row in rows.items():
        command = row.command.casefold()
        executable = row.executable or command.split(maxsplit=1)[0].rsplit("/", 1)[-1]
        if pid in roots:
            roles[pid] = "boxagent"
            continue
        if executable == "windowserver":
            roles[pid] = "windowserver"
            continue
        if executable in {"leagueoflegends", "league of legends"}:
            roles[pid] = "lol_game"
            continue
        if executable.startswith(("leagueclient", "leaguecrashhandler", "riotclient")):
            roles[pid] = "riot_client"
            continue

        parent = row.ppid
        seen = {pid}
        while parent not in roots and parent in rows and parent not in seen:
            seen.add(parent)
            parent = rows[parent].ppid
        if parent not in roots:
            continue
        matched = next(
            (role for marker, role in WORKER_NAMES.items() if marker in row.command), None
        )
        if matched:
            roles[pid] = matched
        elif "game-window-stream" in command:
            roles[pid] = "game_capture"
        elif executable == "screencapture":
            roles[pid] = "screen_capture"
        elif "boxagentwakelistener" in command:
            roles[pid] = "wake_listener"
        elif "electron helper (gpu)" in command or "--type=gpu-process" in command:
            roles[pid] = "electron_gpu_helper"
        elif "electron helper (renderer)" in command or "--type=renderer" in command:
            roles[pid] = "electron_renderer"
        elif "codex" in command and " app-server" in command:
            roles[pid] = "boxagent_codex_app_server"
        else:
            roles[pid] = "boxagent_child"

    result = []
    for pid, role in sorted(roles.items()):
        row, old = rows[pid], previous.get(pid)
        cpu = None
        if (
            old is not None
            and old.command == row.command
            and old.executable == row.executable
            and elapsed > 0
            and row.cpu_seconds >= old.cpu_seconds
        ):
            cpu = round(100 * (row.cpu_seconds - old.cpu_seconds) / elapsed, 2)
        item: ProcessSample = {
            "pid": pid,
            "ppid": row.ppid,
            "role": role,
            "rss_kib": row.rss_kib,
            "cpu_pct": cpu,
        }
        result.append(item)
    return result


def memory_sample() -> dict[str, int | float]:
    vm = output("/usr/bin/vm_stat").decode(errors="replace")
    values: dict[str, int | float] = {}
    for line in vm.splitlines():
        key, _, value = line.partition(":")
        digits = value.strip().rstrip(".")
        if key in VM_KEYS and digits.isdigit():
            values[VM_KEYS[key]] = int(digits)
    page_size = re.search(r"page size of (\d+) bytes", vm)
    if page_size:
        values["page_bytes"] = int(page_size[1])
    sysctl = output("/usr/sbin/sysctl", "vm.swapusage", "kern.memorystatus_vm_pressure_level")
    if not sysctl:
        sysctl = output("/usr/sbin/sysctl", "vm.swapusage")
    swap = re.search(rb"used\s*=\s*([0-9.]+)([KMG])", sysctl)
    if swap:
        values["swap_used_mib"] = float(swap[1]) * {b"K": 1 / 1024, b"M": 1, b"G": 1024}[swap[2]]
    pressure = re.search(rb"memorystatus_vm_pressure_level:\s*(\d+)", sysctl)
    if pressure:
        values["pressure_level"] = int(pressure[1])
    return values


def gpu_sample() -> list[dict[str, float]]:
    raw = output("/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOAccelerator")
    if not raw:
        return []
    try:
        items: object = plistlib.loads(raw)
    except (ValueError, plistlib.InvalidFileException):
        return []
    readings = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            stats = item.get("PerformanceStatistics")
            if not isinstance(stats, dict):
                continue
            reading = {
                name: float(value)
                for field, name in GPU_KEYS.items()
                if isinstance(value := stats.get(field), (int, float))
                and not isinstance(value, bool)
            }
            if reading:
                readings.append(reading)
    return readings


def state_flags(value: object) -> dict[str, bool | str]:
    if not isinstance(value, dict):
        return {}
    flags: dict[str, bool | str] = {
        key: flag for key in STATE_KEYS if isinstance(flag := value.get(key), bool)
    }
    voice = value.get("voice")
    if isinstance(voice, str) and voice in {"off", "connecting", "ready", "stopping"}:
        flags["voice"] = voice
    return flags


def engine_state(data_dir: Path) -> dict[str, object]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.35)
            connection.connect(str(data_dir / "engine.sock"))
            with connection.makefile("rb") as reader:
                row: object = json.loads(reader.readline(1 << 22))
        if (
            isinstance(row, dict)
            and isinstance(event := row.get("event"), dict)
            and event.get("type") == "engine.ready"
            and type(pid := event.get("pid")) is int
        ):
            return {"pid": pid, "state": state_flags(event.get("state"))}
    except (OSError, ValueError):
        pass
    return {}


class EventTail:
    """Read newly appended events. Emit bounded timing and state fields only."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.identity: tuple[int, int] | None = None
        try:
            stat = path.stat()
            self.identity = (stat.st_dev, stat.st_ino)
            self.offset = stat.st_size
        except OSError:
            self.identity = None
            self.offset = 0

    def read(self) -> tuple[list[MetricEvent], int, bool]:
        try:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino)
                if identity != self.identity or stat.st_size < self.offset:
                    self.identity, self.offset = identity, 0
                stream.seek(self.offset)
                chunk = stream.read(EVENT_LIMIT)
                prefix, newline, _partial = chunk.rpartition(b"\n")
                clipped = len(chunk) == EVENT_LIMIT
                if clipped:
                    # A diagnostic window must not accumulate an unbounded backlog.
                    self.offset = stat.st_size
                elif newline:
                    self.offset += len(prefix) + 1
        except OSError:
            return [], 0, False
        events: list[MetricEvent] = []
        event_rows = prefix.splitlines()
        for line in event_rows:
            try:
                row: object = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            kind, at = row.get("type"), row.get("occurred_at")
            if (
                isinstance(kind, str)
                and kind in CONTEXT_EVENTS
                and isinstance(at, (int, float))
                and not isinstance(at, bool)
            ):
                events.append(
                    {"type": kind, "occurred_at": float(at), "state": state_flags(row.get("state"))}
                )
        return events, len(event_rows), clipped


@dataclass(frozen=True)
class Sample:
    timestamp: float
    elapsed_seconds: float
    processes: list[ProcessSample]
    memory: dict[str, int | float]
    gpu: list[dict[str, float]]
    events: list[MetricEvent]
    log_rows: int
    log_clipped: bool
    capture_ms: float
    input_idle_seconds: float | None = None

    def payload(self) -> dict[str, object]:
        return {
            "timestamp": self.timestamp,
            "elapsed_seconds": self.elapsed_seconds,
            "processes": self.processes,
            "memory": self.memory,
            "gpu": self.gpu,
            "events": self.events,
            "log_rows": self.log_rows,
            "log_clipped": self.log_clipped,
            "capture_ms": self.capture_ms,
            "input_idle_seconds": self.input_idle_seconds,
        }


def summarize(samples: list[Sample]) -> dict[str, object]:
    changes: dict[str, int | float] = {}
    for field in ("swapins", "swapouts", "pageouts", "swap_used_mib"):
        values = [sample.memory[field] for sample in samples if field in sample.memory]
        if len(values) >= 2:
            changes[field] = round(values[-1] - values[0], 3)
    peaks: dict[str, dict[str, float]] = {}
    for sample in samples:
        rss_by_role: Counter[str] = Counter()
        cpu_by_role: dict[str, float] = {}
        for proc in sample.processes:
            rss_by_role[proc["role"]] += proc["rss_kib"]
            if (cpu := proc["cpu_pct"]) is not None:
                role = proc["role"]
                cpu_by_role[role] = cpu_by_role.get(role, 0) + cpu
        for role, rss in rss_by_role.items():
            peak = peaks.setdefault(role, {})
            peak["peak_sum_rss_mib"] = max(peak.get("peak_sum_rss_mib", 0), round(rss / 1024, 2))
            if role in cpu_by_role:
                peak["peak_cpu_pct"] = max(peak.get("peak_cpu_pct", 0), round(cpu_by_role[role], 2))
    device = [gpu["device_pct"] for row in samples for gpu in row.gpu if "device_pct" in gpu]
    screen_summary: list[dict[str, float]] = []
    reading_at: float | None = None
    for event in (event for sample in samples for event in sample.events):
        kind, at = event["type"], event["occurred_at"]
        if kind == "context.reading":
            reading_at = at
        elif kind.startswith("context."):
            if kind == "context.updated" and reading_at is not None and at >= reading_at:
                screen_summary.append(
                    {
                        "started_at": reading_at,
                        "ended_at": at,
                        "elapsed_ms": round((at - reading_at) * 1000, 1),
                    }
                )
            reading_at = None
    return {
        "sample_count": len(samples),
        "elapsed_seconds": samples[-1].elapsed_seconds if samples else 0,
        "roles": peaks,
        "memory_counter_delta": changes,
        "gpu_device_pct": {"median": median(device), "max": max(device)} if device else None,
        "event_counts": dict(Counter(event["type"] for row in samples for event in row.events)),
        "screen_summary_cycles": screen_summary,
        "engine_log_rows": sum(row.log_rows for row in samples),
        "log_clipped_samples": sum(row.log_clipped for row in samples),
        "median_capture_ms": (
            round(median(row.capture_ms for row in samples), 2) if samples else None
        ),
    }


def collect(
    destination: Path,
    data_dir: Path,
    seconds: int,
    interval: float,
    *,
    powermetrics: bool,
    event_log: Path | None = None,
    scene: str | None = None,
) -> dict[str, object]:
    rows: list[Sample] = []
    previous: dict[int, Process] = {}
    events = EventTail(event_log or data_dir / "logs/events.jsonl")
    state_before = engine_state(data_dir)
    usage = MacUsage() if scene else None
    quartz = import_module("Quartz") if scene else None
    power: subprocess.Popen[bytes] | None = None
    power_code = None
    interrupted = False
    start = time.monotonic()
    last_process_poll = start
    start_wall = time.time()
    end = start + seconds
    target = start
    power_path = destination / "powermetrics.txt" if powermetrics else Path(os.devnull)
    with power_path.open("wb") as power_log:
        try:
            if powermetrics:
                power = subprocess.Popen(
                    [
                        "/usr/bin/sudo",
                        "-n",
                        "/usr/bin/powermetrics",
                        "--samplers",
                        "cpu_power,gpu_power,thermal",
                        "-i",
                        str(round(interval * 1000)),
                        "-n",
                        str(math.ceil(seconds / interval)),
                        "-a",
                        "0",
                    ],
                    stdout=power_log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                )
            with (destination / "timeline.jsonl").open("w", encoding="utf-8") as timeline:
                while True:
                    now = time.monotonic()
                    wall = time.time()
                    # LoL may replace argv, and the launcher path contains spaces.
                    # Keep the kernel executable name separate from the argument list.
                    executables = parse_executables(
                        output("/bin/ps", "-ww", "-axo", "pid=,comm=").decode(errors="replace")
                    )
                    current = parse_processes(
                        output("/bin/ps", "-ww", "-axo", "pid=,ppid=,rss=,time=,command=").decode(
                            errors="replace"
                        ),
                        executables=executables,
                    )
                    processes = process_sample(current, previous, now - last_process_poll)
                    previous, last_process_poll = current, now
                    if usage is not None:
                        for process in processes:
                            if (counters := usage.sample(process["pid"])) is not None:
                                process["usage"] = counters
                    idle = (
                        float(quartz.CGEventSourceSecondsSinceLastEventType(
                            quartz.kCGEventSourceStateCombinedSessionState,
                            quartz.kCGAnyInputEventType,
                        )) if quartz is not None else None
                    )
                    memory, gpu = memory_sample(), gpu_sample()
                    metric_events, log_rows, clipped = events.read()
                    row = Sample(
                        wall,
                        round(now - start, 3),
                        processes,
                        memory,
                        gpu,
                        metric_events,
                        log_rows,
                        clipped,
                        round((time.monotonic() - now) * 1000, 2),
                        idle,
                    )
                    rows.append(row)
                    timeline.write(json.dumps(row.payload(), ensure_ascii=False) + "\n")
                    timeline.flush()
                    if now >= end:
                        break
                    target += interval
                    while target <= time.monotonic() and target < end:
                        target += interval
                    time.sleep(max(0, min(target, end) - time.monotonic()))
        except KeyboardInterrupt:
            interrupted = True
        finally:
            if power is not None:
                try:
                    power_code = power.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    power.terminate()
                    power_code = power.wait(timeout=3)
    result = {
        "started_at_unix": start_wall,
        "engine_before": state_before,
        "engine_after": engine_state(data_dir),
        "interrupted": interrupted,
        "powermetrics_requested": powermetrics,
        "powermetrics_exit_code": power_code,
        **summarize(rows),
    }
    if scene:
        result.update(benchmark_summary(rows, power_path if powermetrics else None))
    return result


def display_modes() -> list[dict[str, int]]:
    quartz = import_module("Quartz")
    status, displays, _count = quartz.CGGetActiveDisplayList(16, None, None)
    if status != quartz.kCGErrorSuccess:
        return []
    return [
        {"width_px": int(quartz.CGDisplayModeGetPixelWidth(mode)),
         "height_px": int(quartz.CGDisplayModeGetPixelHeight(mode)),
         "width_points": int(quartz.CGDisplayModeGetWidth(mode)),
         "height_points": int(quartz.CGDisplayModeGetHeight(mode))}
        for display in displays if (mode := quartz.CGDisplayCopyDisplayMode(display)) is not None
    ]


def process_resources(rows: list[Sample]) -> dict[str, dict[str, float]]:
    by_role: dict[str, dict[str, list[float]]] = {}
    previous: dict[int, tuple[float, ProcessUsage]] = {}
    for row in rows:
        grouped: dict[str, Counter[str]] = {}
        tree_coverage = True
        tree_has_members = False
        current: dict[int, tuple[float, ProcessUsage]] = {}
        for process in row.processes:
            metrics = {"rss_mib": process["rss_kib"] / 1024}
            if process["cpu_pct"] is not None:
                metrics["cpu_pct"] = process["cpu_pct"]
            if (usage := process.get("usage")) is not None:
                metrics["footprint_mib"] = usage["footprint_bytes"] / 2**20
                current[process["pid"]] = row.elapsed_seconds, usage
                prior = previous.get(process["pid"])
                if prior is not None and prior[1]["start_id"] == usage["start_id"]:
                    elapsed = row.elapsed_seconds - prior[0]
                    if elapsed > 0:
                        for metric in ("disk_written_bytes", "interrupt_wakeups",
                                       "package_idle_wakeups"):
                            if usage[metric] >= prior[1][metric]:
                                metrics[f"{metric}_per_sec"] = (
                                    usage[metric] - prior[1][metric]
                                ) / elapsed
            role = process["role"]
            grouped.setdefault(role, Counter()).update(metrics)
            if role not in {"windowserver", "lol_game", "riot_client"}:
                tree_has_members = True
                tree_coverage &= usage is not None
                grouped.setdefault("boxagent_tree", Counter()).update(metrics)
        previous = current
        if tree_has_members and not tree_coverage:
            grouped["boxagent_tree"].pop("footprint_mib", None)
        for role, totals in grouped.items():
            samples = by_role.setdefault(role, {})
            for name, value in totals.items():
                samples.setdefault(name, []).append(value)
    return {
        role: {name: round(median(values), 3) for name, values in metrics.items()}
        for role, metrics in by_role.items()
    }


def parse_power_samples(power: str) -> list[PowerSample]:
    header = re.compile(
        r"^\*\*\* Sampled system activity \(([^\n]+)\) \((\d+(?:\.\d+)?)ms elapsed\) \*\*\*$",
        re.MULTILINE,
    )
    boundaries = list(header.finditer(power))
    samples: list[PowerSample] = []
    for index, boundary in enumerate(boundaries):
        next_start = boundaries[index + 1].start() if index + 1 < len(boundaries) else len(power)
        window = power[boundary.end():next_start]
        try:
            stamp = datetime.strptime(boundary[1], "%a %b %d %H:%M:%S %Y %z").timestamp()
        except ValueError:
            stamp = None
        # Processor usage comes first and can repeat GPU Power under GPU usage later.
        cpu = re.search(r"^CPU Power:[ \t]+(\d+(?:\.\d+)?) mW", window, re.MULTILINE)
        gpu = re.search(r"^GPU Power:[ \t]+(\d+(?:\.\d+)?) mW", window, re.MULTILINE)
        samples.append({
            "ending_second": stamp, "elapsed_ms": float(boundary[2]),
            "cpu_mw": float(cpu[1]) if cpu else None, "gpu_mw": float(gpu[1]) if gpu else None,
        })
    return samples


def summarize_power(samples: list[PowerSample]) -> dict[str, dict[str, float | int | None]]:
    readings = {
        "CPU": [sample["cpu_mw"] for sample in samples],
        "GPU": [sample["gpu_mw"] for sample in samples],
    }
    summary: dict[str, dict[str, float | int | None]] = {}
    for component, series in readings.items():
        values = [value for value in series if value is not None]
        summary[component] = {"samples": len(values), "median": median(values) if values else None}
    return summary


def benchmark_summary(rows: list[Sample], power_path: Path | None) -> dict[str, object]:
    power = power_path.read_text(errors="replace") if power_path is not None else ""
    return {
        "input_activity_detected": any(
            row.input_idle_seconds is not None
            and row.input_idle_seconds + .05 < row.elapsed_seconds
            for row in rows
        ),
        "input_samples": sum(row.input_idle_seconds is not None for row in rows),
        "resource_process_samples": sum("usage" in p for row in rows for p in row.processes),
        "identified_process_samples": sum(len(row.processes) for row in rows),
        "live_lol_process_samples": sum(
            any(p["role"] == "lol_game" for p in row.processes) for row in rows
        ),
        "process_resource_medians": process_resources(rows),
        "system_power_mw": summarize_power(parse_power_samples(power)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("label", help="short label for this condition, e.g. game-only")
    parser.add_argument("--seconds", type=int, help="defaults to 180 with --scene, otherwise 60")
    parser.add_argument("--scene", choices=("S1", "S2", "S3"), help="record benchmark metadata")
    parser.add_argument("--delay", type=int, default=10, help="seconds before sampling")
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--powermetrics", action="store_true", help="use already authorized sudo")
    parser.add_argument("--out", type=Path, default=ROOT / ".runtime/checks/game-perf")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "BOXAGENT_DATA_DIR", str(Path.home() / "Library/Application Support/BoxAgent")
            )
        ),
    )
    parser.add_argument("--event-log", type=Path, help="override the Engine events.jsonl path")
    args = parser.parse_args()
    if args.seconds is None:
        args.seconds = 180 if args.scene else 60
    if sys.platform != "darwin":
        parser.error("This sampler requires macOS")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", args.label):
        parser.error("label must be 1–40 letters, digits, hyphens or underscores")
    if not (1 <= args.seconds <= 900 and 0 <= args.delay <= 120 and 1 <= args.interval <= 10):
        parser.error("seconds must be 1–900, delay 0–120, interval 1–10")
    destination = args.out.expanduser().resolve() / (
        datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + args.label
    )
    destination.mkdir(parents=True, mode=0o700)
    print(f"{args.label}: recording {args.seconds}s, starting in {args.delay}s", flush=True)
    print(f"Output: {destination}", flush=True)
    time.sleep(args.delay)
    displays = display_modes() if args.scene else []
    power_source = (
        output("/usr/bin/pmset", "-g", "batt").decode().splitlines() if args.scene else []
    )
    summary = collect(
        destination,
        args.data_dir.expanduser(),
        args.seconds,
        args.interval,
        powermetrics=args.powermetrics,
        event_log=args.event_log.expanduser() if args.event_log else None,
        scene=args.scene,
    )
    if args.scene:
        summary.update({
            "scene": args.scene,
            "power_source": power_source[0] if power_source else None,
            "power_source_after": next(iter(
                output("/usr/bin/pmset", "-g", "batt").decode().splitlines()
            ), None),
            "displays_before": displays, "displays_after": display_modes(),
            "standard_duration": 120 <= args.seconds <= 180,
            "runtime_paths_changed": output(
                "/usr/bin/git", "-C", str(ROOT), "ls-files", "-m", "-o", "--exclude-standard",
                "--", "src", "web/panel/desktop", "web/vrm",
            ).decode().splitlines(),
        })
    revision = output("/usr/bin/git", "-C", str(ROOT), "rev-parse", "--short", "HEAD")
    summary.update(
        {
            "label": args.label,
            "interval_seconds": args.interval,
            "source_head": revision.decode().strip(),
            "mac_model": output("/usr/sbin/sysctl", "-n", "hw.model").decode().strip(),
            "mac_ram_bytes": output("/usr/sbin/sysctl", "-n", "hw.memsize").decode().strip(),
            "macos": output("/usr/bin/sw_vers", "-productVersion").decode().strip(),
        }
    )
    target = destination / "summary.json"
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved: {target}")


if __name__ == "__main__":
    main()
