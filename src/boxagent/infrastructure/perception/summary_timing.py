"""Wall-clock intervals shared by the screen summary worker and its diagnostics."""

from typing import TypedDict


class GenerationSpan(TypedDict):
    started_at: float
    first_output_at: float | None
    ended_at: float


class ScreenSummaryTiming(TypedDict):
    started_at: float
    capture_ended_at: float
    preprocess_ended_at: float | None
    ended_at: float
    generation: list[GenerationSpan]


def unix_time(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1e12:
        return float(value)
    return None


def generation_spans(
    value: object, *, earliest: float, latest: float,
) -> list[GenerationSpan]:
    if not isinstance(value, list):
        return []
    spans: list[GenerationSpan] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        start = unix_time(item.get("started_at"))
        end = unix_time(item.get("ended_at"))
        first = unix_time(item.get("first_output_at"))
        if start is None or end is None or not earliest <= start <= end <= latest:
            continue
        if first is not None and not start <= first <= end:
            first = None
        spans.append({"started_at": start, "first_output_at": first, "ended_at": end})
    return spans


def parse_summary_timing(value: object) -> ScreenSummaryTiming | None:
    if not isinstance(value, dict):
        return None
    start = unix_time(value.get("started_at"))
    capture = unix_time(value.get("capture_ended_at"))
    preprocess = unix_time(value.get("preprocess_ended_at"))
    end = unix_time(value.get("ended_at"))
    if start is None or capture is None or end is None or not start <= capture <= end:
        return None
    if preprocess is not None and not capture <= preprocess <= end:
        return None
    return {
        "started_at": start, "capture_ended_at": capture, "preprocess_ended_at": preprocess,
        "ended_at": end,
        "generation": generation_spans(value.get("generation"), earliest=preprocess, latest=end)
        if preprocess is not None else [],
    }
