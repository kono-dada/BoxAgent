"""Offline checks for the multi-hop and matched audio changes."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from boxagent.application.memory_profile import JsonProfileStore
from boxagent.infrastructure.memory import dialogue_support
from boxagent.infrastructure.memory.jev_mem.core.jev_mem_config import JevMemConfig
from boxagent.infrastructure.runtimes.qwen.aoq import AoqRealtimeSession
from boxagent.infrastructure.runtimes.qwen.realtime import QwenRealtimeSession


def test_multihop_config_env_is_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not JevMemConfig().entity_hub_damping
    assert not JevMemConfig().session_diversity_enabled
    monkeypatch.setenv("BOXAGENT_JEV_ENTITY_HUB_DAMPING", "1")
    monkeypatch.setenv("BOXAGENT_JEV_SESSION_DIVERSITY", "false")
    cfg = JevMemConfig.load()
    assert cfg.entity_hub_damping
    assert not cfg.session_diversity_enabled
    monkeypatch.setenv("BOXAGENT_JEV_SESSION_DIVERSITY", " true ")
    assert JevMemConfig.load().session_diversity_enabled
    assert not JevMemConfig.load(entity_hub_damping=False).entity_hub_damping
    monkeypatch.setenv("BOXAGENT_JEV_ENTITY_HUB_DAMPING", "maybe")
    with pytest.raises(ValueError, match="must be 1, 0, true, or false"):
        JevMemConfig.load()


def test_profile_append_and_forget_use_item_provenance(tmp_path: Path) -> None:
    async def exercise() -> None:
        path = "activities.outdoors"
        file = tmp_path / "profile.json"
        store = JsonProfileStore(file)
        await store.apply(
            [
                {"op": "add", "path": path, "value": ["hiking", "kayaking"]},
                {"op": "append", "path": "experiences.travel", "value": "Kyoto"},
                {"op": "append", "path": "interests.music", "value": "jazz"},
                {"op": "append", "path": "topics.art", "value": "watercolor"},
            ],
            memory_id="first",
        )
        delta = await store.apply(
            [{"op": "add", "path": path, "value": ["hiking", "climbing", "hiking"]}],
            memory_id="second",
        )
        assert delta["changed"] == [{"path": path, "value": ["hiking", "kayaking", "climbing"]}]
        delta = await store.apply(
            [{"op": "append", "path": path, "value": "hiking"}],
            memory_id="third",
        )
        assert delta["changed"] == []
        fields = (await JsonProfileStore(file).load())["fields"]
        assert {"experiences.travel", "interests.music", "topics.art"} <= set(fields)
        assert fields[path]["item_sources"]['"hiking"'] == ["first", "second", "third"]

        await store.forget("first")
        fields = (await JsonProfileStore(file).load())["fields"]
        assert fields[path]["value"] == ["hiking", "climbing"]
        assert fields[path]["source_memory_ids"] == ["second", "third"]
        assert await store.forget("second") == []
        fields = (await JsonProfileStore(file).load())["fields"]
        assert fields[path]["value"] == ["hiking"]
        assert fields[path]["item_sources"] == {'"hiking"': ["third"]}
        assert await store.forget("third") == [path]
        assert (await store.load())["fields"] == {}

    asyncio.run(exercise())


@pytest.mark.parametrize("overlap,expected", [(True, 0.13), (False, 0.3)])
@pytest.mark.parametrize("aoq", [False, True])
def test_voice_grace_scheduling(tmp_path: Path, overlap: bool, expected: float, aoq: bool) -> None:
    async def tool(_name: str, _arguments: str, _context: dict[str, object]) -> dict[str, str]:
        return {}

    def emit(_kind: str, **_payload: object) -> None:
        pass

    async def exercise() -> None:
        session = (
            AoqRealtimeSession(
                tool,
                emit,
                workspace_id="fixture",
                sdk_dir=tmp_path,
                work_dir=tmp_path,
                overlap_grace_with_preparation=overlap,
            )
            if aoq
            else QwenRealtimeSession(tool, emit, overlap_grace_with_preparation=overlap)
        )
        session.preparation_task = asyncio.current_task()
        session.voice_response_not_before = 10.13
        sleep = AsyncMock()
        with (
            patch(
                "boxagent.infrastructure.runtimes.qwen.realtime.time",
                SimpleNamespace(monotonic=lambda: 10.0),
            ),
            patch("boxagent.infrastructure.runtimes.qwen.realtime.asyncio.sleep", sleep),
            patch.object(session, "expire_reference", AsyncMock()),
            patch.object(session, "install_reference", AsyncMock()),
            patch.object(session, "_create_response", AsyncMock()),
        ):
            await session.respond_to_query("evidence", query_id="q")
        sleep.assert_awaited_once()
        assert sleep.await_args.args[0] == pytest.approx(expected)

    asyncio.run(exercise())


def test_dialogue_expands_singleton_sessions_before_spending_large_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = datetime(2026, 11, 29, tzinfo=UTC)

    def turn(key: str, session: str, position: int) -> dialogue_support.DialogueTurn:
        return dialogue_support.DialogueTurn(
            key,
            "conversation",
            session,
            "Melanie",
            base + timedelta(minutes=position),
            key,
        )

    crowded = [turn(f"crowded-{i}", "crowded", i) for i in range(103)]
    singleton = [turn(f"{session}-{i}", str(session), i) for session in range(10) for i in range(2)]
    anchors = [crowded[i].key for i in range(1, 102, 3)]
    anchors.extend(turn.key for turn in singleton[::2])
    extra = turn("lexical", "crowded", 105)

    def supporting(*_args: object, **_kwargs: object) -> list[dialogue_support.DialogueTurn]:
        return [extra]

    monkeypatch.setattr(dialogue_support, "supporting_turns", supporting)
    result = dialogue_support.expand_dialogue(
        "Which places did Melanie visit?",
        [*crowded, *singleton, extra],
        anchors,
        "raw",
    )
    assert len(result.support) == 64
    assert {turn.key for turn in singleton[1::2]} <= {turn.key for turn in result.support}
