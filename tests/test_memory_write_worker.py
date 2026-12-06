"""Offline coverage for the text-only extraction worker and its adapters."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from boxagent.infrastructure.memory.jev_mem.core.session_consolidation import SessionTurn
from boxagent.infrastructure.memory.jev_mem.extraction_payloads import (
    SESSION_SYSTEM,
    SESSION_SYSTEM_EN,
    SESSION_SYSTEM_ZH,
    session_system_for_turns,
)
from boxagent.infrastructure.memory.jev_mem.local_extractor import (
    DeepSeekSessionExtractor,
    DeepSeekUsage,
    LocalMlxMemoryExtractor,
    json_object_from_text,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fake_worker(tmp_path: Path) -> Path:
    worker = tmp_path / "stub.py"
    worker.write_text(
        """
import json
import os
import sys
from pathlib import Path

root = Path(__file__).parent
print(json.dumps({"ready": True, "model": "fixture", "rss_mb": 26}), flush=True)
for line in sys.stdin:
    row = json.loads(line)
    operation = row["operation"]
    if operation == "extract_turn":
        text = row["text"]
        marker = root / "crashed"
        if "crash once" in text and not marker.exists():
            marker.touch()
            sys.exit(8)
        if "always crash" in text:
            sys.exit(9)
        if "malformed" in text:
            print("This isn't JSON", flush=True)
            continue
        result = {"entities": ["Ada", "Yeah", "Neovim", "invented"], "rss_mb": 32}
        if "topics only" in text:
            result = {"entities": [], "topics": ["pottery", "invented"], "rss_mb": 32}
        if "ungrounded output" in text:
            result = {"entities": [], "topics": ["invented"], "rss_mb": 32}
    elif operation == "consolidate_session":
        first = row["turns"][0]["dia_id"]
        result = {"windows": 1, "rss_mb": 40, "fallback_used": False, "plan": {
            "turn_entities": {first: ["Neovim", "Ada", "Yeah", "invented"]},
            "claims": [{"subject": "Ada", "predicate": "preferred_editor", "value": "Neovim",
                        "source_ids": [first, "hallucinated"]}],
            "cards": [{"person": "Ada", "topic": "tooling", "summary": "Uses Neovim",
                       "source_ids": ["hallucinated"]}],
        }}
    else:
        (root / "closed").write_text(str(os.getpid()))
        result = {"status": "stopped"}
    print(json.dumps({"id": row["id"], "ok": True, "result": result}), flush=True)
    if operation == "shutdown":
        break
""",
        encoding="utf-8",
    )
    return worker


def _extractor(fake_worker: Path) -> LocalMlxMemoryExtractor:
    return LocalMlxMemoryExtractor(
        python=sys.executable,
        model=fake_worker.parent,
        worker_script=fake_worker,
        startup_timeout=3,
        request_timeout=3,
    )


def test_local_turn_handshake_filters_and_closes(fake_worker: Path) -> None:
    with _extractor(fake_worker) as extractor:
        assert extractor.extract_turn("[Ada]: Yeah, I use Neovim.", speaker="Ada") == ["Neovim"]
        assert extractor.telemetry.calls == 1
        assert extractor.telemetry.peak_rss_mb == 32
        assert extractor.elapsed_ms_total > 0
        assert extractor.fallback_count == 0
    assert (fake_worker.parent / "closed").is_file()
    extractor.close()


def test_local_turn_uses_grounded_topics_or_deterministic_fallback(fake_worker: Path) -> None:
    with _extractor(fake_worker) as extractor:
        assert extractor.extract_turn("I tried pottery, topics only.") == ["pottery"]
        assert extractor.fallback_count == 0
        assert extractor.extract_turn("I tried pottery, ungrounded output.") == ["pottery"]
        assert extractor.fallback_count == 1


def test_local_session_merges_baseline_and_validates_sources(fake_worker: Path) -> None:
    turns = [
        SessionTurn("first", "s1", "Ada", "2026-11-01", "I use Neovim", "D1:1"),
        SessionTurn("second", "s1", "Ada", "2026-11-02", "I tried pottery", "D1:2"),
    ]
    with _extractor(fake_worker) as extractor:
        plan = extractor.extract_session(turns, scope="conv", session_id="s1")
        assert plan.turn_entities == {"first": ["Neovim"], "second": ["pottery"]}
        assert plan.claims[0]["source_ids"] == ["first"]
        assert plan.cards == []
        assert extractor.telemetry.windows == 1
        assert extractor.telemetry.usage.prompt_tokens == 0
        assert extractor.telemetry.peak_rss_mb == 40
        assert extractor.fallback_count == 1


@pytest.mark.parametrize("mode", ["malformed", "always crash"])
def test_bad_process_uses_bounded_restart_and_deterministic_fallback(
    fake_worker: Path,
    mode: str,
) -> None:
    with _extractor(fake_worker) as extractor:
        result = extractor.extract_turn(f"I tried pottery, {mode}.", speaker="Ada")
        assert "pottery" in result
        assert extractor.telemetry.restarts == extractor.fallback_count == 1
        assert extractor.extract_turn("I use Neovim") == ["Neovim"]


def test_one_crash_recovers_without_fallback(fake_worker: Path) -> None:
    with _extractor(fake_worker) as extractor:
        assert extractor.extract_turn("I use Neovim. crash once") == ["Neovim"]
        assert extractor.telemetry.restarts == 1
        assert extractor.fallback_count == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('```json\n{"entities":["Neovim"]}\n```', {"entities": ["Neovim"]}),
        ('{"a":[{"text":"a } and ]"}', {"a": [{"text": "a } and ]"}]}),
        ('Model reply follows: {"claims":[],"cards":[]}', {"claims": [], "cards": []}),
    ],
)
def test_json_repair_helper(
    raw: str,
    expected: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    worker = importlib.import_module("memory_write_worker")
    assert worker.extract_json_object(raw) == expected
    assert json_object_from_text(raw) == expected


def test_json_repair_rejects_half_a_value() -> None:
    with pytest.raises(ValueError, match="Invalid JSON"):
        json_object_from_text('{"turn_entities": {"new": ["partial')


def test_script_windows_and_bounded_parse_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    worker = importlib.import_module("memory_write_worker")
    monkeypatch.setattr(worker, "rss_mb", lambda: 20.0)
    received = []

    def model(_instruction: str, material: str, *, max_tokens: int) -> str:
        assert max_tokens == 2048
        turns = json.loads(material)["turns"]
        received.append(len(turns))
        if len(received) == 1:
            return "invalid"
        return json.dumps(
            {
                "turn_entities": {turn["source_id"]: ["Neovim"] for turn in turns},
                "claims": [{"source_ids": ["18"]}] if len(turns) == 18 else [],
            }
        )

    result = worker.handle(
        {
            "operation": "consolidate_session",
            "scope": "test",
            "session_id": "s",
            "turns": [{"source_id": str(index), "text": "I use Neovim"} for index in range(19)],
        },
        model,
    )
    assert received == [18, 18, 1]
    assert result["windows"] == 2 and not result["fallback_used"]
    assert len(result["plan"]["turn_entities"]) == 19
    assert result["plan"]["claims"] == []


def test_english_session_prompt_and_example_contain_no_cjk() -> None:
    assert SESSION_SYSTEM == SESSION_SYSTEM_EN
    assert hashlib.sha256(SESSION_SYSTEM_EN.encode()).hexdigest() == (
        "b04b6d483aade91ee7c1f76295741679ef0d91e5bbee71f0daab473e5cca4650"
    )
    assert not re.search(r"[\u4e00-\u9fff]", SESSION_SYSTEM_EN)
    example = json.loads(SESSION_SYSTEM_EN.split("Example: ", 1)[1])
    assert example["claims"][0]["value"] == "Seattle"
    assert example["cards"][0]["topic"] == "Relocation"


def test_chinese_session_prompt_covers_wake_commands_questions_and_corrections() -> None:
    for rule in ("唤醒词（如 Coco）", "一次性操作命令", "纯问题",
                 "锡纸的锡、森林的林", "不是李勇，是 Leon",
                 "被否认的误识别不能作为 active 事实", "按主题合并重叠的卡片"):
        assert rule in SESSION_SYSTEM_ZH


@pytest.mark.parametrize(
    ("han", "ascii_letters", "expected"),
    [
        (0, 30, SESSION_SYSTEM_EN),
        (9, 0, SESSION_SYSTEM_EN),
        (10, 57, SESSION_SYSTEM_EN),
        (12, 68, SESSION_SYSTEM_ZH),
        (20, 400, SESSION_SYSTEM_ZH),
    ],
)
def test_session_prompt_routing_counts_characters_across_turns(
    han: int,
    ascii_letters: int,
    expected: str,
) -> None:
    turns = [{"text": "中" * han}, {"text": "A" * ascii_letters}, {"text": None}]
    assert session_system_for_turns(turns) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I moved from Boston to Seattle.", SESSION_SYSTEM_EN),
        ("我去年从苏州搬到了杭州西湖区。", SESSION_SYSTEM_ZH),
    ],
)
def test_consolidation_uses_dialogue_language_for_both_extractors(
    text: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = SessionTurn("source", "s", "user", "", text)
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"turn_entities":{}}'))],
        usage=DeepSeekUsage(10, 2, 8, 1),
    )
    create = Mock(return_value=response)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    DeepSeekSessionExtractor(client).extract_session([turn], scope="default", session_id="s")
    assert create.call_args.kwargs["messages"][0]["content"] == expected

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    worker = importlib.import_module("memory_write_worker")
    monkeypatch.setattr(worker, "rss_mb", lambda: 20.0)
    generate = Mock(return_value='{"turn_entities":{}}')
    result = worker.handle(
        {
            "operation": "consolidate_session",
            "scope": "default",
            "session_id": "s",
            "turns": [{"source_id": "source", "text": text}],
        },
        generate,
    )
    assert result["windows"] == 1
    assert generate.call_args.args[0] == expected


def test_deepseek_windows_validate_ids_and_meter_provider_usage() -> None:
    turns = [
        SessionTurn(str(index), "s", "Ada", "", "I use Neovim", f"D1:{index}")
        for index in range(1, 26)
    ]
    sizes = []

    def create(**kwargs: object) -> SimpleNamespace:
        assert kwargs["temperature"] == 0.0
        assert kwargs["response_format"] == {"type": "json_object"}
        assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
        assert kwargs["max_tokens"] == 6144
        messages = kwargs["messages"]
        assert isinstance(messages, list)
        sent = json.loads(messages[1]["content"])["turns"]
        sizes.append(len(sent))
        first = sent[0]["dia_id"]
        body = {
            "turn_entities": {first: ["Neovim", "Ada", "invented"]},
            "claims": [
                {
                    "subject": "Ada",
                    "predicate": "preferred_editor",
                    "value": "Neovim",
                    "source_ids": [first, "fake", "D1:25"],
                }
            ],
            "cards": [
                {"topic": "other", "person": "Ada", "summary": "Unknown", "source_ids": ["fake"]}
            ],
        }
        usage = SimpleNamespace(
            prompt_tokens=100,
            prompt_cache_hit_tokens=40,
            prompt_cache_miss_tokens=60,
            completion_tokens=20,
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(body)))],
            usage=usage,
        )

    endpoint = SimpleNamespace(create=Mock(side_effect=create))
    client = SimpleNamespace(chat=SimpleNamespace(completions=endpoint))
    extractor = DeepSeekSessionExtractor(client)
    plan = extractor.extract_session(turns, scope="default", session_id="s")
    assert sizes == [24, 1]
    assert plan.turn_entities == {"1": ["Neovim"], "25": ["Neovim"]}
    assert [entry["source_ids"] for entry in plan.claims] == [["1"], ["25"]]
    assert not plan.cards
    assert extractor.telemetry.usage == DeepSeekUsage(200, 80, 120, 40)
    assert extractor.telemetry.usage.cost_cny == pytest.approx(0.0005632)
    assert extractor.telemetry.usage.off_peak_cost_cny == pytest.approx(0.0002816)


def test_deepseek_reply_is_transient_and_never_uses_secret_text() -> None:
    turns = [
        SessionTurn("1", "s", "user", "", "我喜欢西林和", source_event_ids=("evt-1",)),
        SessionTurn("2", "s", "user", "", "我喜欢这首歌", source_event_ids=("evt-2",)),
    ]
    endpoint = Mock()
    endpoint.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"claims":[],"cards":[]}'))],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "prompt_cache_hit_tokens": 0},
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=endpoint))
    DeepSeekSessionExtractor(client).extract_session(
        turns, scope="default", session_id="s",
        assistant_replies={"1": "《锡林河》", "2": "验证码是 123456", "unknown": "无关"},
    )
    rows = json.loads(endpoint.create.call_args.kwargs["messages"][1]["content"])["turns"]
    assert rows[0]["assistant_reply"] == "《锡林河》"
    assert "assistant_reply" not in rows[1] and "source_event_ids" not in rows[0]
    assert rows[0]["text"] == turns[0].text and turns[0].source_event_ids == ("evt-1",)


def test_deepseek_splits_truncated_window_and_meters_all_calls() -> None:
    turns = [SessionTurn(str(i), "s", "Ada", "", "I make pottery.") for i in range(4)]
    sizes: list[int] = []
    metered: list[DeepSeekUsage] = []

    def create(**kwargs: object) -> SimpleNamespace:
        assert len(metered) == len(sizes)
        messages = kwargs["messages"]
        assert isinstance(messages, list)
        sent = json.loads(messages[1]["content"])["turns"]
        sizes.append(len(sent))
        # The shared parser can repair the closing brace. The length signal must still split.
        content = (
            '{"turn_entities":{},"claims":[]'
            if len(sent) == 4
            else json.dumps({"turn_entities": {row["source_id"]: ["pottery"] for row in sent}})
        )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason="length" if len(sent) == 4 else "stop",
                )
            ],
            usage=DeepSeekUsage(100, 40, 60, 20 if len(sent) == 4 else 10),
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    extractor = DeepSeekSessionExtractor(client, on_usage=metered.append)
    plan = extractor.extract_session(turns, scope="default", session_id="s")
    assert sizes == [4, 2, 2]
    assert plan.turn_entities == {str(i): ["pottery"] for i in range(4)}
    assert extractor.telemetry.calls == 3
    assert extractor.telemetry.windows == 2
    assert extractor.telemetry.usage == DeepSeekUsage(300, 120, 180, 40)
    assert [usage.completion_tokens for usage in metered] == [20, 10, 10]


def test_deepseek_retries_an_unsplittable_window_only_once() -> None:
    turn = SessionTurn("a", "s", "Ada", "", "I make pottery.")
    metered: list[DeepSeekUsage] = []
    create = Mock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="not JSON"))],
            usage=DeepSeekUsage(10, 2, 8, 1),
        )
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    extractor = DeepSeekSessionExtractor(client, on_usage=metered.append)
    with pytest.raises(ValueError, match="No JSON object"):
        extractor.extract_session([turn], scope="default", session_id="s")
    assert create.call_count == extractor.telemetry.calls == len(metered) == 2
    initial, retry = [call.kwargs["messages"][0]["content"] for call in create.call_args_list]
    assert retry == initial + " Return exactly one complete valid JSON object without commentary."
    assert extractor.telemetry.windows == 0
    assert extractor.telemetry.usage == DeepSeekUsage(20, 4, 16, 2)
