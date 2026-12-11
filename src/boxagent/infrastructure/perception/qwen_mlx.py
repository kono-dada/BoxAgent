"""可替换的本地桌面观察适配器，与语音、任务执行器和形象系统无关。"""

import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal, NotRequired, Protocol, TextIO, TypedDict

from boxagent.core.errors import append_jsonl
from boxagent.core.paths import SOURCE_ROOT
from boxagent.domain.memory.visual import VisualFrame
from boxagent.infrastructure.perception.summary_timing import parse_summary_timing
from boxagent.infrastructure.perception.windows import WindowInfo, WindowRect

logger = logging.getLogger(__name__)

# 连续这么多次截图失败才停止观察；单次失败多为窗口正在切换、缩放或关闭。
MAX_CAPTURE_FAILURES = 3
_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")


def clean_summary(text: str) -> str:
    """去掉复读的句子，并丢弃被长度上限截断的半句。

    小模型偶尔把同一句话重复到 max_tokens；这里按句去重（忽略首尾空白），
    保留第一次出现的顺序。若最后一句没有结束标点且前面已有完整句子，
    视为截断残句并丢弃。
    """
    seen, kept = set(), []
    for match in _SENTENCE.finditer(text.strip()):
        sentence = match.group(0).strip()
        key = sentence.rstrip("。！？!?")
        if not key or key in seen:
            continue
        seen.add(key)
        kept.append(sentence)
    if len(kept) > 1 and not kept[-1].endswith(("。", "！", "？", "!", "?")):
        kept.pop()
    return "".join(kept)


def focused_window(
    *, bundle_id: str | None = None, allow_fullscreen: bool = True,
) -> WindowInfo | None:
    """选择前台应用最上层的普通窗口；不截整屏，也不改变焦点。"""
    if sys.platform == "win32":
        from boxagent.infrastructure.perception.windows import (
            focused_window as windows_focused_window,
        )
        return windows_focused_window()
    if sys.platform != "darwin":
        raise RuntimeError(f"不支持的桌面操作系统：{sys.platform}")
    import AppKit as AK
    app = AK.NSWorkspace.sharedWorkspace().frontmostApplication()
    if (not app or app.processIdentifier() == os.getpid()
            or (bundle_id is not None and app.bundleIdentifier() != bundle_id)):
        return None
    pid, name, identifier = (
        app.processIdentifier(), str(app.localizedName()), str(app.bundleIdentifier() or "")
    )
    window = _mac_window(pid, name, identifier, {0})
    if window is None and allow_fullscreen:
        import Quartz as Q

        window = _mac_window(pid, name, identifier, {Q.CGShieldingWindowLevel()})
    return window


def _mac_onscreen_windows() -> Sequence[Mapping[str, object]]:
    import Quartz as Q

    return Q.CGWindowListCopyWindowInfo(
        Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements,
        Q.kCGNullWindowID,
    ) or ()


def _mac_window(
    pid: int, app: str, bundle_id: str, layers: set[int], *,
    windows: Sequence[Mapping[str, object]] | None = None,
) -> WindowInfo | None:
    for window in _mac_onscreen_windows() if windows is None else windows:
        layer = window.get("kCGWindowLayer")
        number = window.get("kCGWindowNumber")
        alpha = window.get("kCGWindowAlpha", 1)
        bounds = window.get("kCGWindowBounds")
        if (window.get("kCGWindowOwnerPID") == pid
                and isinstance(layer, int) and layer in layers
                and isinstance(number, int)
                and isinstance(alpha, (int, float)) and alpha > 0
                and isinstance(bounds, dict)
                and bounds.get("Width", 0) > 80 and bounds.get("Height", 0) > 80):
            return {"id": number, "app": app, "bundle_id": bundle_id, "layer": layer,
                    "bounds": {"x": round(bounds["X"]), "y": round(bounds["Y"]),
                               "width": round(bounds["Width"]), "height": round(bounds["Height"])}}
    return None


class ForegroundGame(TypedDict):
    game: Literal["lol", "wuwa"]
    bounds: WindowRect | None
    shield_offset: NotRequired[int]
    dock_onscreen: NotRequired[bool]


_LOL_BUNDLE_ID = "com.riotgames.LeagueofLegends.GameClient"


def _mac_lol_window(windows: Sequence[Mapping[str, object]] | None = None) -> WindowInfo | None:
    import AppKit as AK
    import Quartz as Q

    workspace = AK.NSWorkspace.sharedWorkspace()
    front = workspace.frontmostApplication()
    shield = Q.CGShieldingWindowLevel()
    if front and str(front.bundleIdentifier() or "").casefold() == _LOL_BUNDLE_ID.casefold():
        window = _mac_window(
            front.processIdentifier(), str(front.localizedName()),
            str(front.bundleIdentifier()), {0, shield},
            windows=windows,
        )
        if window is not None:
            return window

    # Exclusive fullscreen can hold the physical display while AppKit still
    # reports the launcher or an app on a different monitor as frontmost.
    status, displays, _count = Q.CGGetActiveDisplayList(16, None, None)
    if status != Q.kCGErrorSuccess:
        return None
    captured_bounds: set[tuple[int, int, int, int]] = set()
    for display in displays:
        if Q.CGDisplayIsCaptured(display):
            rect = Q.CGDisplayBounds(display)
            captured_bounds.add((
                round(rect.origin.x), round(rect.origin.y),
                round(rect.size.width), round(rect.size.height),
            ))
    if not captured_bounds:
        return None
    for app in AK.NSRunningApplication.runningApplicationsWithBundleIdentifier_(_LOL_BUNDLE_ID):
        window = _mac_window(
            app.processIdentifier(), str(app.localizedName()), _LOL_BUNDLE_ID, {shield},
            windows=windows,
        )
        if (
            window is not None
            and (bounds := window.get("bounds")) is not None
            and (bounds["x"], bounds["y"], bounds["width"], bounds["height"]) in captured_bounds
        ):
            return window
    return None


def lol_capture_window() -> WindowInfo | None:
    """Select the live game for LoL-only screen summaries."""
    if sys.platform == "darwin":
        return _mac_lol_window()
    window = focused_window(allow_fullscreen=False)
    if window is not None and window["app"].strip().casefold() in {
        "league of legends", "leagueoflegends"
    }:
        return window
    return None


def foreground_game(dock_owner_pid: int | None = None) -> ForegroundGame | None:
    if sys.platform not in {"darwin", "win32"}:
        return None
    if sys.platform == "darwin":
        import Quartz as Q

        windows = _mac_onscreen_windows() if dock_owner_pid is not None else None
        window = _mac_lol_window(windows)
        if window is not None:
            result: ForegroundGame = {"game": "lol", "bounds": window.get("bounds")}
            shield = Q.CGShieldingWindowLevel()
            if window.get("layer") == shield:
                result["shield_offset"] = (
                    shield + 1 - Q.CGWindowLevelForKey(Q.kCGScreenSaverWindowLevelKey)
                )
                if windows is not None:
                    result["dock_onscreen"] = any(
                        item.get("kCGWindowOwnerPID") == dock_owner_pid
                        and item.get("kCGWindowLayer") == shield + 1
                        for item in windows
                    )
            return result
    window = focused_window(allow_fullscreen=False)
    if window is None:
        return None
    app = window["app"].strip().casefold()
    if sys.platform == "win32" and app in {"league of legends", "leagueoflegends"}:
        return {"game": "lol", "bounds": window.get("bounds")}
    if window.get("bundle_id") == "com.kurogame.mingchao" or app in {"wuthering waves", "鸣潮"}:
        return {"game": "wuwa", "bounds": window.get("bounds")}
    return None


class SummaryPublisher(Protocol):
    def __call__(self, kind: str, /, **data: object) -> None: ...


class WindowSummary:
    def __init__(
        self, emit: SummaryPublisher, interval: float = 15, model: str | Path | None = None,
        max_size: int = 960, *, workspace: str | Path | None = None,
        python: str | Path | None = None, worker_script: str | Path | None = None,
        log_path: str | Path | None = None,
        window_allowed: Callable[[WindowInfo], bool] | None = None,
        vision_bundle: Path | None = None,
        window_for_capture: Callable[[], WindowInfo | None] | None = None,
        timing_log_path: Path | None = None,
    ) -> None:
        self.workspace = Path(workspace or Path.cwd())
        self.emit, self.interval = emit, interval
        self.model = Path(
            model
            or self.workspace
            / (
                ".runtime/models/qwen3.5-0.8b"
                if os.name == "nt"
                else ".runtime/models/qwen3.5-0.8b-mlx"
            )
        )
        self.python = Path(
            python
            or self.workspace
            / (
                ".runtime/vision-venv/Scripts/python.exe"
                if os.name == "nt"
                else ".runtime/vision-venv/bin/python"
            )
        )
        self.worker_script = Path(worker_script) if worker_script is not None else None
        self.log_path = Path(log_path or self.workspace / ".runtime/pet/context-worker.log")
        self.max_size = max_size
        self.process: asyncio.subprocess.Process | None = None
        self.task: asyncio.Task[None] | None = None
        self.capture_failures = 0
        self.latest_frame: VisualFrame | None = None
        self.inference_lock = asyncio.Lock()
        self.observation_requested = asyncio.Event()
        self.model_errors: TextIO | None = None
        self.window_allowed = window_allowed
        self.window_for_capture = window_for_capture
        self.vision_bundle = vision_bundle
        self.timing_log_path = timing_log_path

    async def stop(self) -> None:
        self.latest_frame = None
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        await self._stop_model()

    def _capture_window(self) -> WindowInfo | None:
        if self.window_for_capture is None:
            return focused_window()
        return self.window_for_capture()

    def current_frame(self, *, requested_at: float) -> VisualFrame | None:
        frame = self.latest_frame
        if frame is None or not 0 <= time.time() - frame.captured_at <= 45 \
                or not 0 <= requested_at - frame.captured_at <= 45:
            return None
        window = self._capture_window()
        if window is None or (self.window_allowed is not None and not self.window_allowed(window)):
            return None
        return frame if window["app"] == frame.app and window["id"] == frame.window_id else None

    async def _stop_model(self) -> None:
        process, self.process = self.process, None
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self.model_errors:
            self.model_errors.close()
            self.model_errors = None

    async def _ensure_model(self) -> None:
        if self.process and self.process.returncode is None:
            return
        if not self.model.is_dir() or not self.python.exists():
            raise RuntimeError("缺少本地视觉环境或模型")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.model_errors = self.log_path.open("a")
        worker = ([str(self.worker_script)] if self.worker_script is not None else
                  ["-m", "boxagent.infrastructure.perception.window_summary_worker"])
        command = [str(self.python), "-u", *worker, str(self.model)]
        if self.vision_bundle is not None:
            command.extend(("--review-coreml-bundle", str(self.vision_bundle)))
        self.process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=self.model_errors,
            env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT), "HF_HUB_OFFLINE": "1",
                 "TOKENIZERS_PARALLELISM": "false"})
        await self.reply(120)

    async def _infer(self, path: Path, question: str = "", *, analysis_prompt: str = "",
                     max_tokens: int | None = None,
                     window: WindowInfo | None = None,
                     structured_review: bool = False) -> dict[str, object]:
        async with self.inference_lock:
            try:
                await self._ensure_model()
                request: dict[str, object] = {"image": str(path), "question": question}
                if analysis_prompt:
                    request["analysis_prompt"] = analysis_prompt
                if max_tokens is not None:
                    request["max_tokens"] = max_tokens
                if structured_review:
                    request["structured_review"] = True
                if window is not None:
                    request.update(app=window["app"], title=window.get("title", ""))
                    if self.timing_log_path is not None:
                        request["measure_timing"] = True
                if self.process is None or self.process.stdin is None:
                    raise RuntimeError("本地模型进程未打开输入通道")
                writer = self.process.stdin
                writer.write((json.dumps(request) + "\n").encode())
                await writer.drain()
                return await self.reply(180 if sys.platform == "win32" else 60)
            except (asyncio.CancelledError, TimeoutError, RuntimeError, ValueError, OSError):
                # An unread reply must never become the next request's answer.
                await self._stop_model()
                raise

    async def analyze_image(
        self, image: bytes, prompt: str, *, max_tokens: int | None = None,
        structured_review: bool = False,
    ) -> str:
        """Return the raw local answer to a host-supplied visual analysis prompt."""
        with tempfile.TemporaryDirectory(prefix="boxagent-game-review-") as directory:
            path = Path(directory) / "clip.jpg"
            path.write_bytes(image)
            result = await self._infer(path, analysis_prompt=prompt, max_tokens=max_tokens,
                                       structured_review=structured_review)
        return str(result.get("summary", "")).strip()

    async def describe(self, image: bytes, question: str) -> str:
        """Reread saved bytes locally; no new desktop capture or image upload."""
        with tempfile.TemporaryDirectory(prefix="boxagent-memory-look-") as directory:
            path = Path(directory) / "source.png"
            path.write_bytes(image)
            result = await self._infer(path, question[:500])
        text = clean_summary(str(result.get("summary", "")))
        if not text:
            raise RuntimeError("原图回看没有返回可见内容")
        return text

    async def capture(self, window_id: int, path: Path) -> None:
        if sys.platform == "win32":
            from boxagent.infrastructure.perception.windows import capture_window
            await asyncio.to_thread(capture_window, window_id, path)
        elif sys.platform == "darwin":
            await self.command("/usr/sbin/screencapture", "-x", "-o", "-l",
                               str(window_id), str(path))
        else:
            raise RuntimeError(f"不支持的桌面操作系统：{sys.platform}")

    async def command(self, *args: str) -> None:
        process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL,
                                                       stderr=asyncio.subprocess.PIPE)
        try:
            _, error = await asyncio.wait_for(process.communicate(), 8)
            if process.returncode:
                raise RuntimeError(error.decode(errors="replace"))
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    async def reply(self, timeout: float) -> dict[str, object]:
        if self.process is None or self.process.stdout is None:
            raise RuntimeError("本地模型进程未打开输出通道")
        line = await asyncio.wait_for(self.process.stdout.readline(), timeout)
        if not line:
            raise RuntimeError("本地模型进程已退出")
        result: object = json.loads(line)
        if not isinstance(result, dict):
            raise RuntimeError("本地模型响应必须是 JSON 对象")
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def request_observation(self) -> None:
        self.observation_requested.set()

    async def run(self) -> None:
        self.task = asyncio.current_task()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.emit("context.loading", context_status="正在加载本地模型…", context_text="")
            while True:
                self.observation_requested.clear()
                started = time.monotonic()
                await self.observe()
                remaining = max(.1, self.interval - (time.monotonic() - started))
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.observation_requested.wait(), remaining)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("desktop observation stopped", exc_info=True)
            with self.log_path.open("a") as errors:
                errors.write(f"\n观察失败：{exc!r}\n")
            self.emit("context.error", context_enabled=False, context_text="", context_status=
                      "桌面观察已暂停，请检查屏幕录制权限及本地模型环境")
        finally:
            self.latest_frame = None
            await self._stop_model()

    async def observe(self) -> None:
        window = self._capture_window()
        if not window:
            self.latest_frame = None
            self.emit("context.waiting", context_text="", context_status="等待可读取的前台窗口")
            return
        if self.window_allowed is not None and not self.window_allowed(window):
            self.latest_frame = None
            self.emit("context.waiting", context_text="", context_app="", context_window_id=0,
                      context_at=0, context_status="LOL 陪玩仅观察游戏窗口；请将游戏切到前台")
            return
        title = window.get("title", "")
        if window["app"].lower() == "electron" and title.startswith("BoxAgent ·"):
            self.latest_frame = None
            # Do not feed the assistant's own previous claims back as screen facts.
            self.emit("context.updated", context_status="", context_text=(
                f"当前前台是桌宠自身窗口「{title}」。"
                "其中聊天消息是历史文字，不能据此判断其他网页或应用已打开。"
                "若要观察其他应用，需要先切换到目标窗口。"),
                context_app=window["app"], context_window_id=window["id"], context_at=time.time())
            return
        self.emit("context.reading", context_status="正在观察前台窗口…")
        captured_at = time.time()
        observed = await self._observe_image(window)
        if observed is None:
            return
        image_bytes, result = observed
        # 推理期间切换窗口时丢弃过时结果，避免把旧内容当作当前上下文。
        if self._capture_window() != window or (
                self.window_allowed is not None and not self.window_allowed(window)):
            self.latest_frame = None
            self.emit("context.stale", context_text="", context_status="窗口已切换，等待下一次观察")
            return
        summary = result.get("summary", "")
        raw = summary.strip() if isinstance(summary, str) else ""
        text = clean_summary(raw)
        if len(text) < len(raw):
            logger.info("summary cleaned", extra={"data": {
                "raw_chars": len(raw), "clean_chars": len(text)}})
        if not text:
            raise RuntimeError("模型返回空摘要")
        self.latest_frame = VisualFrame(image_bytes, text, captured_at, window["app"], window["id"])
        self.emit("context.updated", context_status="", context_text=text,
                  context_app=window["app"], context_window_id=window["id"],
                  context_at=captured_at)

    async def _observe_image(
        self, window: WindowInfo,
    ) -> tuple[bytes, dict[str, object]] | None:
        from PIL import Image

        # 临时图片随本轮结束删除，模型和图片均不上传云端。
        with tempfile.TemporaryDirectory(prefix="boxagent-context-") as directory:
            path = Path(directory) / "window.png"
            started_at = time.time()
            capture_ended_at = started_at
            preprocess_ended_at: float | None = None
            generation: object = None
            try:
                try:
                    try:
                        await self.capture(window["id"], path)
                    finally:
                        capture_ended_at = time.time()
                except (RuntimeError, TimeoutError, OSError) as exc:
                    # 窗口关闭、缩放或暂时拒绝截图时跳过这一轮，连续失败才报错。
                    self.capture_failures += 1
                    logger.warning("window capture failed (%d/%d) app=%s: %s",
                                   self.capture_failures, MAX_CAPTURE_FAILURES,
                                   window["app"], str(exc).strip() or type(exc).__name__)
                    if self.capture_failures >= MAX_CAPTURE_FAILURES:
                        raise
                    self.emit("context.waiting", context_text="",
                              context_status="前台窗口暂时无法截图，稍后重试")
                    return None
                self.capture_failures = 0
                with Image.open(path) as source:
                    image = source.convert("RGB")
                    image.thumbnail((self.max_size, self.max_size))
                    image.save(path)
                image_bytes = path.read_bytes()
                preprocess_ended_at = time.time()
                result = await self._infer(path, window=window)
                generation = result.pop("generation_timing", None)
                return image_bytes, result
            finally:
                if self.timing_log_path is not None:
                    timing = parse_summary_timing({
                        "started_at": started_at, "capture_ended_at": capture_ended_at,
                        "preprocess_ended_at": preprocess_ended_at, "ended_at": time.time(),
                        "generation": generation,
                    })
                    if timing is not None:
                        try:
                            append_jsonl(self.timing_log_path, timing)
                        except OSError:
                            logger.warning("could not write screen summary timing")
