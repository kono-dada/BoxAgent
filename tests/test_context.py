"""验证过时上下文丢弃、临时图片清理和独立生命周期。"""

import asyncio
import json
import runpy
import time
import unittest
from collections.abc import Callable
from concurrent.futures import Future
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from boxagent.application.assistant import BoxAgentApplication
from boxagent.infrastructure.perception.qwen_mlx import (
    WindowSummary,
    focused_window,
    foreground_game,
    lol_capture_window,
)
from boxagent.infrastructure.perception.summary_timing import GenerationSpan

VISION_WORKER = "boxagent.infrastructure.perception.window_summary_worker"
CPU_DRAFT_MODULE = "boxagent.infrastructure.perception.wuwa_cpu_draft"


class ContextTests(unittest.IsolatedAsyncioTestCase):
    def test_phase_timer_preserves_eos_and_records_the_first_token_only(self) -> None:
        timed_generate = runpy.run_module(VISION_WORKER, alter_sys=True)["timed_generate"]
        eos = Mock(side_effect=lambda token: token == 0)
        tokenizer = SimpleNamespace(stopping_criteria=eos)
        processor = SimpleNamespace(tokenizer=tokenizer)
        model = SimpleNamespace(config=SimpleNamespace(eos_token_id=[0]))
        answer = object()

        def generate(
            target: object, inputs: object, prompt: str, *,
            stopping_criteria: Callable[[int], bool],
        ) -> object:
            self.assertIs(target, model)
            self.assertIs(inputs, processor)
            self.assertEqual(prompt, "prompt")
            tokenizer.stopping_criteria = stopping_criteria
            self.assertFalse(stopping_criteria(1))
            self.assertTrue(stopping_criteria(0))
            return answer

        spans: list[GenerationSpan] = []
        with patch("time.time", side_effect=[10.0, 11.0, 13.0]):
            self.assertIs(timed_generate(generate, spans, model, processor, "prompt"), answer)
        eos.reset.assert_called_once_with([0])
        self.assertIs(tokenizer.stopping_criteria, eos)
        self.assertEqual(spans, [{"started_at": 10.0, "first_output_at": 11.0, "ended_at": 13.0}])

    async def test_observation_timing_log_contains_only_time_boundaries(self) -> None:
        with TemporaryDirectory() as directory:
            log = Path(directory) / "summary-timing.jsonl"
            observer = WindowSummary(
                lambda *_args, **_kwargs: None, timing_log_path=log,
                window_for_capture=lambda: {"app": "Test window", "id": 1, "title": "private"},
            )

            async def capture(window_id: int, path: Path) -> None:
                Image.new("RGB", (8, 8)).save(path)

            async def reply(timeout: float) -> dict[str, object]:
                started_at = time.time()
                return {
                    "summary": "测试文字。",
                    "generation_timing": [{
                        "started_at": started_at, "first_output_at": time.time(),
                        "ended_at": time.time(), "content": "private",
                    }],
                }

            write = Mock()
            observer.process = SimpleNamespace(
                returncode=None, stdin=SimpleNamespace(write=write, drain=AsyncMock()),
            )
            observer.capture, observer.reply = capture, reply
            await observer.observe()
            assert json.loads(write.call_args.args[0])["measure_timing"] is True
            record = json.loads(log.read_text())
            span, = record["generation"]
            assert record["started_at"] <= record["capture_ended_at"]
            assert record["capture_ended_at"] <= record["preprocess_ended_at"]
            assert record["preprocess_ended_at"] <= span["started_at"] <= span["first_output_at"]
            assert span["first_output_at"] <= span["ended_at"] <= record["ended_at"]
            assert "private" not in log.read_text()
            assert observer.latest_frame is not None
            assert observer.latest_frame.caption == "测试文字。"

    async def test_worker_launch_forwards_the_optional_vision_bundle(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "python"
            executable.touch()
            bundle = root / "wuwa-coreml"
            for configured_bundle in (None, bundle):
                flags = ("--review-coreml-bundle", str(bundle)) if configured_bundle else ()
                observer = WindowSummary(
                    lambda *_args, **_kwargs: None,
                    workspace=root, model=root, python=executable,
                    vision_bundle=configured_bundle,
                )
                observer.reply = AsyncMock(return_value={"ready": True})
                try:
                    with patch(
                        "boxagent.infrastructure.perception.qwen_mlx.asyncio.create_subprocess_exec",
                        return_value=SimpleNamespace(returncode=0),
                    ) as launch:
                        await observer._ensure_model()
                    observer.reply.assert_awaited_once_with(120)
                    self.assertEqual(launch.call_args.args, (
                        str(executable), "-u", "-m",
                        "boxagent.infrastructure.perception.window_summary_worker",
                        str(root), *flags,
                    ))
                finally:
                    await observer.stop()

    def test_worker_uses_shared_acceleration_for_plain_and_structured_input(self) -> None:
        serve = runpy.run_module(VISION_WORKER, alter_sys=True)["serve_mlx"]
        common = {"image": "clip.jpg", "analysis_prompt": "描述画面"}
        review = '{"observation":"最右侧的角色跳起。","observed_frames":[5,6],"scene":"fighting"}'
        moment = review.replace("fighting", "moment")
        answers = [
            "可见两个目标。", review, review[:-1], moment, "?", 'unclear"}',
            "未能复盘", "bad", "第一轮原文",
        ]
        generate = Mock(side_effect=(
            [SimpleNamespace(text=answer) for answer in answers] + [RuntimeError("retry failed")]
        ))
        draft = object()
        startup: Future[object] = Future()
        startup.set_result(draft)
        requests = [common] + [{**common, "structured_review": True}] * 6
        messages = StringIO("\n".join(map(json.dumps, requests)) + "\n")
        output = StringIO()
        with (
            patch("sys.stdin", messages), patch("sys.stdout", output),
            patch.dict(serve.__globals__, {"summarize_image": generate}),
            patch.dict("sys.modules", {CPU_DRAFT_MODULE: SimpleNamespace(
                ReviewCheckpoint=lambda: SimpleNamespace(deferred_first_reply=False),
            )}),
        ):
            serve(object(), object(), {"model_type": "qwen3_5"}, draft_startup=startup)
        self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()], [
            {"ready": True}, {"summary": "可见两个目标。"},
            {"summary": review}, {"summary": review}, {"summary": moment},
            {"summary": '{"scene":"unclear"}'}, {"summary": "未能复盘"}, {"summary": "第一轮原文"},
        ])
        self.assertTrue(all(call.kwargs["cpu_draft"] is draft for call in generate.call_args_list))
        checkpoints = [call.kwargs["checkpoint"] for call in generate.call_args_list]
        self.assertIsNone(checkpoints[0])
        self.assertEqual(len({id(checkpoint) for checkpoint in checkpoints[1:]}), 6)
        for primary, retry in zip(checkpoints[4::2], checkpoints[5::2], strict=True):
            self.assertIs(primary, retry)
        self.assertEqual(
            [call.kwargs.get("prefix", "") for call in generate.call_args_list],
            ["", "", "", "", "", '{"scene":"', "", '{"scene":"', "", '{"scene":"'],
        )

    def test_fenced_review_prioritizes_the_retry_and_preserves_the_full_fallback(self) -> None:
        worker = runpy.run_module(VISION_WORKER, alter_sys=True)
        summarize = worker["summarize_request"]
        req = {"image": "clip.jpg", "analysis_prompt": "复盘", "structured_review": True}
        primary = '{"scene":"settled","observation":"角色停下。","observed_frames":[1,6]}'
        fenced = f"```json\r\n{primary}\r\n```"
        valid_retry = 'fighting","observation":"角色跳起。","observed_frames":[3,6]}'
        for retry, full, expected in (
            (valid_retry, fenced, '{"scene":"' + valid_retry),
            ("无效", fenced, primary),
            (OSError("retry unavailable"), fenced, primary),
            ("无效", "完整的第一轮原文", "完整的第一轮原文"),
        ):
            state = SimpleNamespace(deferred_first_reply=True)
            results = [SimpleNamespace(text="```"),
                       retry if isinstance(retry, OSError) else SimpleNamespace(text=retry),
                       SimpleNamespace(text=full)]
            generate = Mock(side_effect=results)
            with (
                patch.dict(summarize.__globals__, {"summarize_image": generate}),
                patch.dict("sys.modules", {CPU_DRAFT_MODULE: SimpleNamespace(
                    ReviewCheckpoint=Mock(return_value=state),
                )}),
            ):
                answer = summarize(req, None, None, {"model_type": "qwen3_5"}, object(), None)
            self.assertEqual(answer, expected)
            self.assertEqual(generate.call_count, 2 if retry == valid_retry else 3)
            self.assertEqual(generate.call_args_list[1].kwargs["prefix"], '{"scene":"')

        for invalid in (
            f"解释\n{fenced}", f"{fenced}\n其他内容", f"{fenced}\n{fenced}",
            '```json\n{"scene":"unknown"}\n```',
            '```json\n{"scene":"settled","observation":"未写完\n```',
        ):
            self.assertIsNone(worker["fenced_review"](invalid))

    def test_vision_route_survives_a_frame_gap_and_is_shared_by_format_retries(self) -> None:
        modules = {"mlx": SimpleNamespace(core=Mock()), "mlx.core": Mock(), "numpy": Mock()}
        with patch.dict("sys.modules", modules):
            worker = runpy.run_module(CPU_DRAFT_MODULE, alter_sys=True)
        choose, checkpoint = worker["WuwaCpuDraft"].under_gpu_pressure, worker["ReviewCheckpoint"]
        load = Mock(side_effect=[100, 75, 99, 40, 39, 35, 100, -1])
        draft = SimpleNamespace(previous_gpu_pressure=None, gpu_load=load)
        wait = Mock()
        with patch.dict(choose.__globals__, {"sleep": wait}):
            review = checkpoint()
            self.assertTrue(choose(draft, review))
            self.assertTrue(choose(draft, review))
            self.assertEqual(load.call_count, 1)
            self.assertTrue(choose(draft, checkpoint()))
            self.assertFalse(choose(draft, checkpoint()))
            self.assertFalse(choose(draft))
            self.assertTrue(choose(draft))
            self.assertTrue(choose(draft))
        self.assertEqual(wait.call_count, 2)

        idle = SimpleNamespace(previous_gpu_pressure=False, gpu_load=Mock(side_effect=[35, 95, 40]))
        review = checkpoint()
        with patch.dict(choose.__globals__, {"sleep": wait}):
            self.assertFalse(choose(idle, review))
            self.assertTrue(choose(idle, review))
            self.assertFalse(choose(idle, review))
        self.assertEqual(wait.call_count, 2)

    def test_repeated_draft_must_match_every_token_on_an_independent_cache(self) -> None:
        arrays = SimpleNamespace(array=lambda values, dtype: values, int32=int,
                                 all=lambda value: SimpleNamespace(item=lambda: value))
        modules = {"mlx": SimpleNamespace(core=arrays), "mlx.core": arrays, "numpy": Mock()}
        with patch.dict("sys.modules", modules):
            worker = runpy.run_module(CPU_DRAFT_MODULE, alter_sys=True)
        propose, verify = worker["repeated_tail"], worker["matches_target_tail"]
        self.assertEqual(propose(list(range(40)), 30), [])
        self.assertEqual(propose([1, 2, 3] * 12, 5), [1, 2, 3, 1, 2])
        self.assertEqual(propose([7] * 30, 70), [7] * 70)

        active = SimpleNamespace(state=[13])
        for mismatch in (False, True):
            shadow = SimpleNamespace(state=[])
            target = Mock()
            target.make_cache.return_value = [shadow]

            def forward(
                ids: list[list[int]], cache: list[SimpleNamespace], fail: bool = mismatch,
                expected_cache: SimpleNamespace = shadow,
            ) -> SimpleNamespace:
                self.assertIs(cache[0], expected_cache)
                self.assertIsNot(cache[0].state, active.state)
                cache[0].state[0] += len(ids[0])
                result = [7] * len(ids[0])
                if fail and cache[0].state[0] == 83:
                    result[-1] = 8
                return SimpleNamespace(logits=[result])

            target.side_effect = forward
            with patch.dict(verify.__globals__, {"greedy_tokens": lambda scores: scores,
                                                 "clear_winners": lambda *args: True}):
                self.assertEqual(verify(target, [active], 7, [7] * 70, None, [], None, 64),
                                 not mismatch)
            self.assertEqual(active.state, [13])

    def test_review_opening_preserves_eos_and_restores_tokenizer(self) -> None:
        worker = runpy.run_module(VISION_WORKER, alter_sys=True)
        first = worker["generate_review_opening"]
        core = SimpleNamespace()
        with patch.dict("sys.modules", {"mlx": SimpleNamespace(core=core), "mlx.core": core,
                                        "numpy": SimpleNamespace()}):
            draft_module = runpy.run_module(CPU_DRAFT_MODULE, alter_sys=True)
            checkpoint = draft_module["ReviewCheckpoint"]
        pieces = {1: " ", 2: "`", 3: "``", 4: "{", 5: "}", 6: "```", 7: ""}
        eos = Mock(side_effect=lambda token: token == 7)
        tokenizer = SimpleNamespace(
            stopping_criteria=eos, decode=lambda ids: "".join(pieces[token] for token in ids),
        )
        model = SimpleNamespace(config=SimpleNamespace(eos_token_id=7))
        processor = SimpleNamespace(tokenizer=tokenizer)
        for ids, kept, deferred in (
            ([1, 2, 3, 4], [1, 2], True),
            ([4, 6, 5, 7], [4, 6, 5], False),
            ([7, 6], [], False),
        ):
            state = checkpoint()

            def generate(
                target: object, adapter: object, prompt: str, *,
                stopping_criteria: Callable[[int], bool], input_tokens: list[int] = ids,
            ) -> list[int]:
                tokenizer.stopping_criteria = stopping_criteria
                result: list[int] = []
                for token in input_tokens:
                    if stopping_criteria(token):
                        break
                    result.append(token)
                return result

            self.assertEqual(first(generate, state, model, processor, "prompt"), kept)
            self.assertEqual(state.deferred_first_reply, deferred)
            self.assertIs(tokenizer.stopping_criteria, eos)

        with self.assertRaises(RuntimeError):
            first(Mock(side_effect=RuntimeError("decode failed")), state, model, processor,
                  "prompt")
        self.assertIs(tokenizer.stopping_criteria, eos)

    def test_review_feature_scope_ends_after_each_request(self) -> None:
        worker = runpy.run_module(VISION_WORKER, alter_sys=True)
        summarize = worker["summarize_request"]
        scope = worker["_review_image"]
        seen: list[object] = []

        def decode(*args: object, **kwargs: object) -> SimpleNamespace:
            seen.append(kwargs["review_image"])
            return SimpleNamespace(text='fighting"}' if "prefix" in kwargs else "?")

        with patch.dict(summarize.__globals__, {"summarize_image": decode}):
            for _ in range(2):
                result = summarize({"image": "clip.jpg", "analysis_prompt": "描述画面",
                                    "structured_review": True}, None, None,
                                   {"model_type": "qwen3_5"}, None, None)
                self.assertEqual(result, '{"scene":"fighting"}')
                self.assertIsNone(scope.get())
        self.assertIsNotNone(seen[0])
        self.assertIs(seen[0], seen[1])
        self.assertIs(seen[2], seen[3])
        self.assertIsNot(seen[0], seen[2])
        def fail(*args: object, **kwargs: object) -> None:
            self.assertIs(scope.get(), seen[0])
            raise OSError("decode failed")

        with (
            patch.dict("sys.modules", {
                "mlx_vlm.generate.dispatch": SimpleNamespace(generate=fail),
                "mlx_vlm.prompt_utils": SimpleNamespace(apply_chat_template=Mock(return_value="p")),
            }),
            self.assertRaises(OSError),
        ):
            worker["summarize_image"](None, None, {}, "clip.jpg", review_image=seen[0])
        self.assertIsNone(scope.get())

    def test_review_pixels_are_scoped_to_one_image(self) -> None:
        module = runpy.run_module("boxagent.infrastructure.perception.vision_inputs")
        adapter = module["QwenImageInputs"]
        scope = module["for_review"]
        original = Mock(return_value={"pixel_values": "custom"})
        processor = SimpleNamespace(image_processor=adapter(original, None))
        red = Image.new("RGB", (2, 2), "red")
        blue = Image.new("RGB", (2, 2), "blue")
        pack = Mock(side_effect=lambda img: {"pixel_values": img.getpixel((0, 0))})
        core = SimpleNamespace(array=Mock(side_effect=lambda value: value))
        with (
            patch.dict("sys.modules", {"mlx": SimpleNamespace(core=core), "mlx.core": core}),
            patch.object(adapter, "_pack", pack),
        ):
            first = scope(processor).image_processor
            self.assertIs(first([red]), first([red]))
            self.assertEqual(first([red], min_pixels=100), {"pixel_values": "custom"})
            original.assert_called_once_with(images=[red], min_pixels=100)
            second = scope(processor).image_processor
            self.assertEqual(second([blue])["pixel_values"], (0, 0, 255))
            self.assertEqual(first([red])["pixel_values"], (255, 0, 0))
            shared = processor.image_processor
            self.assertIsNot(shared([red]), shared([blue]))
        self.assertEqual(pack.call_count, 4)
        self.assertEqual(core.array.call_count, 2)
        other = SimpleNamespace(image_processor=object())
        self.assertIs(scope(other), other)

    def test_focused_window_accepts_an_unlisted_fullscreen_game(self) -> None:
        front = SimpleNamespace(
            bundleIdentifier=lambda: "example.unlisted.game",
            processIdentifier=lambda: 42,
            localizedName=lambda: "Unlisted Game",
        )
        appkit = SimpleNamespace(NSWorkspace=Mock())
        appkit.NSWorkspace.sharedWorkspace.return_value.frontmostApplication.return_value = front
        quartz = SimpleNamespace(CGShieldingWindowLevel=lambda: 2147483628)
        fullscreen = {"id": 12, "app": "Unlisted Game", "layer": 2147483628}
        with (
            patch.dict("sys.modules", {"AppKit": appkit, "Quartz": quartz}),
            patch("boxagent.infrastructure.perception.qwen_mlx.sys.platform", "darwin"),
            patch("boxagent.infrastructure.perception.qwen_mlx.os.getpid", return_value=1),
            patch(
                "boxagent.infrastructure.perception.qwen_mlx._mac_window",
                side_effect=[None, fullscreen],
            ) as window,
        ):
            self.assertEqual(focused_window(), fullscreen)
            self.assertEqual([call.args[-1] for call in window.call_args_list],
                             [{0}, {2147483628}])

    def test_foreground_dock_recognizes_only_the_real_lol_shield_window(self) -> None:
        bundle = Mock(return_value="com.riotgames.LeagueofLegends.GameClient")
        front = SimpleNamespace(
            bundleIdentifier=bundle,
            processIdentifier=lambda: 42,
            localizedName=lambda: "League Of Legends",
        )
        appkit = SimpleNamespace(NSWorkspace=Mock())
        appkit.NSWorkspace.sharedWorkspace.return_value.frontmostApplication.return_value = front
        quartz = SimpleNamespace(
            CGShieldingWindowLevel=lambda: 2147483628,
            CGWindowLevelForKey=lambda _: 1000,
            kCGScreenSaverWindowLevelKey=13,
            kCGErrorSuccess=0,
            CGGetActiveDisplayList=lambda *_args: (0, (), 0),
        )
        rect = {"x": 0, "y": 0, "width": 1920, "height": 1200}
        with (
            patch.dict("sys.modules", {"AppKit": appkit, "Quartz": quartz}),
            patch("boxagent.infrastructure.perception.qwen_mlx.sys.platform", "darwin"),
            patch(
                "boxagent.infrastructure.perception.qwen_mlx._mac_window",
                return_value={"id": 7, "layer": 2147483628, "bounds": rect},
            ) as window,
        ):
            self.assertEqual(
                foreground_game(), {"game": "lol", "bounds": rect, "shield_offset": 2147482629}
            )
            window.assert_called_once_with(
                42, "League Of Legends", bundle(), {0, 2147483628}, windows=None,
            )
            with patch(
                "boxagent.infrastructure.perception.qwen_mlx._mac_onscreen_windows",
                return_value=[
                    {"kCGWindowOwnerPID": 123, "kCGWindowLayer": 3},
                    {"kCGWindowOwnerPID": 456, "kCGWindowLayer": 2147483629},
                ],
            ) as onscreen:
                self.assertEqual(foreground_game(123), {
                    "game": "lol", "bounds": rect, "shield_offset": 2147482629,
                    "dock_onscreen": False,
                })
                window.assert_called_with(
                    42, "League Of Legends", bundle(), {0, 2147483628},
                    windows=onscreen.return_value,
                )
                onscreen.return_value.append({
                    "kCGWindowOwnerPID": 123, "kCGWindowLayer": 2147483629,
                })
                self.assertEqual(foreground_game(123), {
                    "game": "lol", "bounds": rect, "shield_offset": 2147482629,
                    "dock_onscreen": True,
                })
            bundle.return_value = "com.riotgames.LeagueofLegends.LeagueClientUx"
            window.return_value = None
            self.assertIsNone(foreground_game())
            self.assertEqual(window.call_args.args[-1], {0})

    def test_lol_exclusive_display_remains_visible_with_a_stale_foreground_app(self) -> None:
        front = SimpleNamespace(bundleIdentifier=lambda: "com.example.accelerator",
                                processIdentifier=lambda: 21,
                                localizedName=lambda: "Game accelerator")
        game = SimpleNamespace(bundleIdentifier=lambda: "com.riotgames.LeagueofLegends.GameClient",
                                processIdentifier=lambda: 42,
                                localizedName=lambda: "League Of Legends")
        appkit = SimpleNamespace(NSWorkspace=Mock())
        workspace = appkit.NSWorkspace.sharedWorkspace.return_value
        workspace.frontmostApplication.return_value = front
        appkit.NSRunningApplication = SimpleNamespace(
            runningApplicationsWithBundleIdentifier_=Mock(return_value=[game])
        )
        rect = {"x": 0, "y": 0, "width": 3840, "height": 2160}
        screen = SimpleNamespace(
            origin=SimpleNamespace(x=0, y=0),
            size=SimpleNamespace(width=3840, height=2160),
        )
        capture = Mock(return_value=True)
        shield_level = 2147483628
        quartz = SimpleNamespace(
            kCGErrorSuccess=0, CGGetActiveDisplayList=lambda *_args: (0, (3,), 1),
            CGDisplayIsCaptured=capture, CGDisplayBounds=lambda _display: screen,
            CGShieldingWindowLevel=lambda: shield_level, CGWindowLevelForKey=lambda _key: 1000,
            kCGScreenSaverWindowLevelKey=13,
        )
        game_window = {"id": 7, "app": "League Of Legends", "layer": shield_level, "bounds": rect}
        with (
            patch.dict("sys.modules", {"AppKit": appkit, "Quartz": quartz}),
            patch("boxagent.infrastructure.perception.qwen_mlx.sys.platform", "darwin"),
            patch(
                "boxagent.infrastructure.perception.qwen_mlx._mac_window",
                side_effect=lambda pid, *_args, **_kwargs: game_window if pid == 42 else None,
            ) as select_window,
        ):
            self.assertEqual(lol_capture_window(), game_window)
            self.assertEqual(
                foreground_game(), {"game": "lol", "bounds": rect, "shield_offset": 2147482629}
            )
            select_window.assert_called_with(42, "League Of Legends", game.bundleIdentifier(),
                                             {shield_level}, windows=None)
            screen.origin.x = 50
            self.assertIsNone(lol_capture_window())
            self.assertIsNone(foreground_game())
            screen.origin.x = 0
            capture.return_value = False
            self.assertIsNone(lol_capture_window())
            self.assertIsNone(foreground_game())

    async def test_lol_screen_reference_uses_only_the_game_window(self) -> None:
        from boxagent.bootstrap.engine import current_screen_reference
        from boxagent.core.states import Snapshot

        state = Snapshot(context_enabled=True, context_text="浏览器页面", context_app="Browser",
                         context_at=time.time(), context_window_id=1, lol_companion_enabled=True)
        with (
            patch("boxagent.infrastructure.perception.focused_window",
                  return_value={"id": 1, "app": "Browser"}),
            patch("boxagent.infrastructure.perception.qwen_mlx.lol_capture_window",
                  return_value={"id": 2, "app": "League of Legends"}),
        ):
            self.assertEqual(current_screen_reference(state), "")
            state.context_app = "League of Legends"
            state.context_window_id = 2
            state.context_text = "游戏画面"
            self.assertEqual(current_screen_reference(state), "")
            state.lol_companion_status = "voice_waiting"
            self.assertIn("游戏画面", current_screen_reference(state))
            state.lol_companion_enabled = False
            self.assertEqual(current_screen_reference(state), "")
            state.context_app = "Browser"
            state.context_window_id = 1
            state.context_text = "浏览器页面"
            self.assertIn("浏览器页面", current_screen_reference(state))

    async def test_observation_request_interrupts_the_idle_interval(self) -> None:
        observed = asyncio.Event()
        calls = 0

        async def observe() -> None:
            nonlocal calls
            calls += 1
            observed.set()

        with TemporaryDirectory() as directory:
            observer = WindowSummary(lambda *_args, **_kwargs: None, interval=60,
                                     log_path=Path(directory) / "context.log")
            observer.observe = observe
            runner = asyncio.create_task(observer.run())
            try:
                await asyncio.wait_for(observed.wait(), 1)
                observed.clear()
                observer.request_observation()
                await asyncio.wait_for(observed.wait(), 1)
                self.assertEqual(calls, 2)
            finally:
                await observer.stop()
                await asyncio.gather(runner, return_exceptions=True)

    async def test_lol_mode_never_captures_other_foreground_windows(self) -> None:
        events = []
        observer = WindowSummary(lambda kind, **data: events.append((kind, data)),
            window_allowed=lambda w: w["app"] == "League of Legends")
        observer.capture = AsyncMock()
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value={"id": 1, "app": "Browser"}):
            await observer.observe()
        observer.capture.assert_not_awaited()
        self.assertEqual(events[-1][0], "context.waiting")
        self.assertEqual(events[-1][1]["context_text"], "")

    async def test_lol_scope_change_during_inference_discards_other_window(self) -> None:
        events = []
        game_only = False
        observer = WindowSummary(
            lambda kind, **data: events.append((kind, data)),
            window_allowed=lambda w: not game_only or w["app"] == "League of Legends",
        )
        observer.process = SimpleNamespace(
            returncode=None, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )

        async def reply(timeout):
            nonlocal game_only
            game_only = True
            return {"summary": "浏览器文字。"}

        async def capture(window_id, path):
            Image.new("RGB", (100, 100)).save(path)

        observer.capture, observer.reply = capture, reply
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value={"id": 1, "app": "Browser"}):
            await observer.observe()
        self.assertEqual(events[-1][0], "context.stale")
        self.assertFalse(any(kind == "context.updated" for kind, _ in events))

    async def test_companion_chat_cannot_recycle_previous_screen_claims(self) -> None:
        events = []
        observer = WindowSummary(lambda kind, **fields: events.append((kind, fields)))
        observer.capture = AsyncMock()
        window = {"id": 7, "app": "electron", "title": "BoxAgent · 对话"}
        with patch(
            "boxagent.infrastructure.perception.qwen_mlx.focused_window", return_value=window
        ):
            await observer.observe()
        observer.capture.assert_not_awaited()
        kind, fields = events[-1]
        self.assertEqual(kind, "context.updated")
        self.assertIn("桌宠自身窗口", fields["context_text"])
        self.assertEqual(fields["context_window_id"], 7)

    async def test_capture_is_deleted_and_switched_window_result_discarded(self):
        for switched in (False, True):
            events, paths = [], []
            observer = WindowSummary(
                lambda kind, _events=events, **fields: _events.append((kind, fields))
            )
            observer.process = SimpleNamespace(
                returncode=None, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
            )
            observer.reply = AsyncMock(return_value={"summary": "正在阅读代码"})

            async def capture(*args: Path, saved_paths: list[Path] = paths) -> None:
                path = Path(args[-1])
                saved_paths.append(path)
                Image.new("RGB", (1600, 900)).save(path)

            observer.capture = capture
            first = {"id": 1, "app": "测试窗口"}
            second = {"id": 2, "app": "另一个窗口"} if switched else first
            with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                       side_effect=[first, second]):
                await observer.observe()
            self.assertEqual(events[-1][0], "context.stale" if switched else "context.updated")
            self.assertFalse(paths[0].exists())

    async def test_pause_cancels_observer_without_touching_executor(self):
        runtime = BoxAgentApplication(Mock(), Mock(), None)
        observer = WindowSummary(runtime.emit)
        observer.task = asyncio.create_task(asyncio.sleep(60))
        runtime.observer = observer
        await runtime.toggle_context()
        self.assertIsNone(observer.task)
        self.assertEqual(runtime.state.task, "idle")
        runtime.execution_service.executor_factory.assert_not_called()
        self.assertEqual(runtime.state.context_status, "屏幕总结已关闭")


class CaptureFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_timeout_is_retried_and_process_is_reaped(self):
        events = []
        observer = WindowSummary(lambda kind, **fields: events.append(kind))
        observer.process = SimpleNamespace(
            returncode=None, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        observer.reply = AsyncMock(return_value={"summary": "正在阅读代码。"})
        process = SimpleNamespace(returncode=None, communicate=AsyncMock(),
                                  kill=Mock(), wait=AsyncMock())
        window = {"id": 7, "app": "测试窗口"}

        async def timeout(awaitable, seconds):
            awaitable.close()
            raise TimeoutError

        with (
            patch(
                "boxagent.infrastructure.perception.qwen_mlx.focused_window", return_value=window
            ),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=process)),
            patch("asyncio.wait_for", timeout),
            patch("boxagent.infrastructure.perception.qwen_mlx.sys.platform", "darwin"),
        ):
            await observer.observe()
        self.assertEqual(events[-1], "context.waiting")
        self.assertEqual(observer.capture_failures, 1)
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()

        async def capture(*args):
            Image.new("RGB", (400, 300)).save(Path(args[-1]))

        observer.capture = capture
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value=window):
            await observer.observe()
        self.assertEqual(events[-1], "context.updated")
        self.assertEqual(observer.capture_failures, 0)

    async def test_mixed_capture_failures_share_the_retry_limit(self):
        events = []
        observer = WindowSummary(lambda kind, **fields: events.append(kind))
        observer.capture = AsyncMock(side_effect=[
            RuntimeError("could not create image from window"),
            TimeoutError(), OSError("capture unavailable")])
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value={"id": 7, "app": "测试窗口"}):
            await observer.observe()
            await observer.observe()
            self.assertEqual(events[-1], "context.waiting")
            with self.assertRaises(OSError):
                await observer.observe()
        self.assertEqual(observer.capture_failures, 3)

    async def test_capture_cancellation_is_not_a_retry(self):
        observer = WindowSummary(lambda kind, **fields: None)
        observer.capture = AsyncMock(side_effect=asyncio.CancelledError)
        with (
            patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                  return_value={"id": 7, "app": "测试窗口"}),
            self.assertRaises(asyncio.CancelledError),
        ):
            await observer.observe()
        self.assertEqual(observer.capture_failures, 0)

    async def test_transient_capture_failure_skips_round_until_limit(self):
        from boxagent.infrastructure.perception.qwen_mlx import MAX_CAPTURE_FAILURES

        events = []
        observer = WindowSummary(lambda kind, **fields: events.append(kind))
        observer.capture = AsyncMock(side_effect=RuntimeError(
            "could not create image from window\n"))
        window = {"id": 7, "app": "测试窗口"}
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value=window):
            for _ in range(MAX_CAPTURE_FAILURES - 1):
                await observer.observe()
            self.assertEqual(events[-1], "context.waiting")
            with self.assertRaises(RuntimeError):
                await observer.observe()

    async def test_successful_capture_resets_failure_count(self):
        observer = WindowSummary(lambda kind, **fields: None)
        observer.process = SimpleNamespace(
            returncode=None, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        observer.reply = AsyncMock(return_value={"summary": "正在阅读代码。"})
        failures = [RuntimeError("could not create image from window")]

        async def capture(*args):
            if failures:
                raise failures.pop()
            Image.new("RGB", (400, 300)).save(Path(args[-1]))

        observer.capture = capture
        window = {"id": 7, "app": "测试窗口"}
        with patch("boxagent.infrastructure.perception.qwen_mlx.focused_window",
                   return_value=window):
            await observer.observe()
            self.assertEqual(observer.capture_failures, 1)
            await observer.observe()
        self.assertEqual(observer.capture_failures, 0)


class SummaryCleanupTests(unittest.TestCase):
    def test_repeated_sentences_are_removed_in_order(self):
        from boxagent.infrastructure.perception.qwen_mlx import clean_summary

        text = ("界面显示一个文档。文档中提到了A和B。文档中提到了A和B。"
                "文档中提到了A和B。右侧是目录。")
        self.assertEqual(clean_summary(text), "界面显示一个文档。文档中提到了A和B。右侧是目录。")

    def test_truncated_tail_is_dropped_but_single_fragment_kept(self):
        from boxagent.infrastructure.perception.qwen_mlx import clean_summary

        self.assertEqual(
            clean_summary("界面显示一个文档。当前界面显示“Agent"), "界面显示一个文档。"
        )
        self.assertEqual(clean_summary("只有半句没有句号"), "只有半句没有句号")
