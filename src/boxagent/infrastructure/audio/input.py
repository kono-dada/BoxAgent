"""Explicit-device PCM input for realtime capture; never mutates system default input."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any, Protocol

import pyaudio

from boxagent.infrastructure.audio.input_selection import find_pyaudio_input_device_index


class PcmInput(Protocol):
    """Protocol implemented by explicit external microphone readers."""

    sample_rate: int

    def start(self) -> None: ...
    def close(self) -> None: ...


class DeviceInput:
    """Bounded input-only PyAudio stream feeding AOQ external audio capture."""

    def __init__(
        self,
        name: str,
        on_frame: Callable[[bytes], None],
        on_error: Callable[[str], None],
        *,
        sample_rate: int = 16000,
        frames_per_buffer: int = 320,
    ) -> None:
        self.name = name
        self.on_frame = on_frame
        self.on_error = on_error
        self.sample_rate = sample_rate
        self.frames_per_buffer = frames_per_buffer
        self.lock = threading.Lock()
        self.closed = False
        self.failed = False
        self.stream: Any = None
        self._thread: threading.Thread | None = None
        self.audio = pyaudio.PyAudio()
        try:
            index = find_pyaudio_input_device_index(self.audio, name)
            if index is None:
                raise RuntimeError(f"非蓝牙麦克风 {name} 未连接或存在重名")
            self.device_index = index
            self.stream = self.audio.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=self.sample_rate,
                input=True,
                output=False,
                input_device_index=self.device_index,
                frames_per_buffer=self.frames_per_buffer,
            )
        except Exception:
            self.close()
            raise

    def start(self) -> None:
        """Start background polling of the non-Bluetooth microphone."""
        with self.lock:
            if self.closed or self._thread is not None:
                return
            thread = threading.Thread(
                target=self._run, name="boxagent-aoq-ext-input", daemon=True
            )
            self._thread = thread
        thread.start()

    def _run(self) -> None:
        while True:
            with self.lock:
                if self.closed or self.stream is None:
                    return
                stream = self.stream
            try:
                pcm = stream.read(self.frames_per_buffer, exception_on_overflow=False)
            except Exception as exc:
                self._report_error(str(exc))
                return
            if pcm:
                try:
                    self.on_frame(pcm)
                except Exception as exc:
                    self._report_error(str(exc))
                    return

    def _report_error(self, detail: str) -> None:
        notify = False
        with self.lock:
            if not self.closed and not self.failed:
                self.failed = True
                notify = True
        if notify:
            self.on_error(f"非蓝牙麦克风 {self.name} 读取失败：{detail}")

    def close(self) -> None:
        """Stop polling and release the PortAudio input stream and session."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            stream, self.stream = self.stream, None
            thread, self._thread = self._thread, None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.stop_stream()
            with contextlib.suppress(Exception):
                stream.close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)
        with contextlib.suppress(Exception):
            self.audio.terminate()
