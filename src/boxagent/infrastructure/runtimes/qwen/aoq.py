"""AOQ transport for Qwen Realtime on macOS.

The model protocol remains the same JSON event stream used by the WebSocket
adapter. AOQ owns the audio track and native capture. Playback stays native
unless an explicit output device opts into the SDK's external-rendering path.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Self, TypedDict, Unpack

from boxagent.infrastructure.audio.input import PcmInput
from boxagent.infrastructure.audio.input_selection import resolve_non_bluetooth_input_decision
from boxagent.infrastructure.audio.output import PcmOutput
from boxagent.infrastructure.runtimes.qwen.realtime import (
    MODELS,
    QwenRealtimeSession,
    _EventSink,
    _RealtimeOptions,
    _ToolHandler,
    _WireEvent,
)

_AOQ_DELEGATE_CLASS: Any = None  # PyObjC assigns the native alloc/init API at runtime.


class AoqUnavailable(RuntimeError):
    """AOQ cannot be selected or initialized on this installation."""


@dataclass(frozen=True)
class AoqRelay:
    endpoint: str
    port: int
    route_index: int
    tcp_port: int = 0


@dataclass(frozen=True)
class AoqToken:
    token: str
    sid: str
    cert_fingerprint: str
    relay_endpoints: tuple[AoqRelay, ...]
    workspace_id_hash: str
    expires_in_seconds: int = 0

    @classmethod
    def from_payload(cls, payload: object) -> Self:
        if not isinstance(payload, dict):
            raise AoqUnavailable("AOQ Token 响应必须是 JSON 对象")
        raw_relays = payload.get("clientRelayEndpoints") or ()
        if not isinstance(raw_relays, (list, tuple)) or any(
            not isinstance(item, dict) for item in raw_relays
        ):
            raise AoqUnavailable("AOQ Token 中的 relay 端点格式无效")
        info = payload.get("extraInfo") or {}
        if not isinstance(info, dict):
            raise AoqUnavailable("AOQ Token 中的 extraInfo 格式无效")
        relays = tuple(
            AoqRelay(
                endpoint=str(item.get("endpoint") or ""),
                port=int(item.get("port") or 0),
                route_index=int(item.get("route_index", index)),
                tcp_port=int(item.get("tcp_port") or 0),
            )
            for index, item in enumerate(raw_relays)
        )
        token = cls(
            token=str(payload.get("aoqTokenForClient") or ""),
            sid=str(payload.get("sid") or ""),
            cert_fingerprint=str(payload.get("clientRelayCertFingerprint") or ""),
            relay_endpoints=relays,
            workspace_id_hash=str(info.get("workspaceIdHash") or ""),
            expires_in_seconds=int(payload.get("sidExpiresInSecs") or 0),
        )
        missing = []
        for name, value in (
                ("aoqTokenForClient", token.token),
                ("sid", token.sid),
                ("clientRelayCertFingerprint", token.cert_fingerprint),
                ("clientRelayEndpoints", token.relay_endpoints),
                ("extraInfo.workspaceIdHash", token.workspace_id_hash)):
            if not value:
                missing.append(name)
        if any(not item.endpoint or item.port <= 0 for item in token.relay_endpoints):
            missing.append("clientRelayEndpoints.endpoint/port")
        if missing:
            raise AoqUnavailable("AOQ Token 响应缺少字段：" + ", ".join(missing))
        return token


class _TokenResponse(Protocol):
    def read(self) -> bytes: ...


class _TokenOpener(Protocol):
    def __call__(
        self, request: urllib.request.Request, /, *, timeout: float
    ) -> AbstractContextManager[_TokenResponse]: ...


class AoqTokenClient:
    """Exchange a DashScope API key for a short-lived AOQ connection token."""

    def __init__(
        self,
        *,
        api_key: str | None,
        workspace_id: str,
        region: str = "cn-beijing",
        timeout: float = 15,
        opener: _TokenOpener | None = None,
    ) -> None:
        self.api_key = str(api_key or "")
        self.workspace_id = str(workspace_id or "")
        self.region = str(region or "cn-beijing")
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen

    @property
    def endpoint(self) -> str:
        return (f"https://{self.workspace_id}.{self.region}.maas.aliyuncs.com"
                "/api/v1/webrtc/realtime")

    def allocate(self, model: str) -> AoqToken:
        if not self.api_key:
            raise AoqUnavailable("未配置 DASHSCOPE_API_KEY")
        if not self.workspace_id:
            raise AoqUnavailable("未配置 BOXAGENT_DASHSCOPE_WORKSPACE_ID")
        request = urllib.request.Request(
            self.endpoint + "?" + urllib.parse.urlencode({"model": model}),
            data=b"{}",
            method="POST",
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
                "x-dashscope-rtc-transport": "moq",
            },
        )
        try:
            with self.opener(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise AoqUnavailable(
                f"AOQ Token 请求失败（HTTP {exc.code}）：{detail}") from exc
        except (OSError, ValueError) as exc:
            raise AoqUnavailable("AOQ Token 请求失败：" + str(exc)) from exc
        return AoqToken.from_payload(payload)


def aoq_preflight(
    *, sdk_dir: str | Path, workspace_id: str, platform: str | None = None
) -> tuple[bool, str]:
    """Return ``(available, reason)`` without loading native code."""
    if (platform or sys.platform) != "darwin":
        return False, "AOQ 当前只在 macOS 桌面端启用"
    if not str(workspace_id or "").strip():
        return False, "未配置 BOXAGENT_DASHSCOPE_WORKSPACE_ID"
    root = Path(sdk_dir)
    missing = [name for name in ("AoqClientSdk.framework", "PluginOpus.framework")
               if not (root / name).is_dir()]
    if missing:
        return False, "AOQ SDK 缺少 " + ", ".join(missing)
    return True, ""


class AoqFramework:
    """Thin PyObjC bridge around the vendor framework."""

    _active_lock = threading.Lock()
    _active = False

    def __init__(
        self,
        *,
        sdk_dir: str | Path,
        work_dir: str | Path,
        event_callback: Callable[[_WireEvent], None],
        playback_callback: Callable[[bool], None] | None = None,
        output_device: str = "",
    ) -> None:
        self.sdk_dir = Path(sdk_dir)
        self.work_dir = Path(work_dir)
        self.event_callback = event_callback
        self.playback_callback = playback_callback or (lambda _active: None)
        self.output_device = output_device
        self.output: PcmOutput | None = None
        self._output_error = False
        self.output_pcm_bytes = 0
        self.input: PcmInput | None = None
        self._external_input_stream_id = "mic"
        self._external_input_active = False
        self._external_input_sequence = 0
        self._input_lock = threading.Lock()
        self._input_error = False
        # Vendor selectors and class allocations are resolved by PyObjC at runtime.
        self.engine: Any = None
        self.delegate: Any = None
        self._classes: dict[str, Any] = {}
        self._closed = False
        self._playback_observed = False
        self.last_playback_frame_at = 0.0
        self._media_enabled = False
        self._owns_singleton = False

    def _load(self) -> None:
        try:
            import objc
            from Foundation import NSData, NSObject
        except ImportError as exc:
            raise AoqUnavailable("AOQ 需要 PyObjC/Cocoa 运行时") from exc
        for name in ("PluginOpus", "AoqClientSdk"):
            path = self.sdk_dir / f"{name}.framework"
            if not path.is_dir():
                raise AoqUnavailable(f"AOQ Framework 不存在：{path}")
            try:
                objc.loadBundle(name, globals(), bundle_path=str(path))
            except Exception as exc:
                raise AoqUnavailable(f"AOQ Framework 加载失败（{name}）：{exc}") from exc
        names = (
            "AoqClientEngine", "AoqCreateConfig", "AoqConnectConfig",
            "AoqTrackParam", "AoqRelayEndpoint", "AoqDataMsg",
            "AoqAudioCaptureConfig", "AoqAudioPlaybackConfig",
            "AoqAudioCodecConfig", "AoqAudioObserverConfig",
        )
        try:
            self._classes = {name: objc.lookUpClass(name) for name in names}
        except Exception as exc:
            raise AoqUnavailable("AOQ Objective-C 接口不完整：" + str(exc)) from exc
        for optional_name in ("AoqAudioExternalStreamConfig", "AoqAudioFrameData"):
            with contextlib.suppress(Exception):
                self._classes[optional_name] = objc.lookUpClass(optional_name)

        global _AOQ_DELEGATE_CLASS
        if _AOQ_DELEGATE_CLASS is None:
            class AoqPythonDelegate(NSObject):
                owner: AoqFramework

                @objc.typedSelector(b"v@:q@")
                def onError_message_(self, code: int, message: object) -> None:
                    self.owner.event_callback({
                        "type": "_aoq.error", "code": int(code),
                        "message": str(message),
                    })

                @objc.typedSelector(b"v@:q@")
                def onWarning_message_(self, code: int, message: object) -> None:
                    self.owner.event_callback({
                        "type": "_aoq.warning", "code": int(code),
                        "message": str(message),
                    })

                @objc.typedSelector(b"v@:q")
                def onConnectionStatusChange_(self, status: int) -> None:
                    self.owner.event_callback({
                        "type": "_aoq.connection", "status": int(status),
                    })

                def onStats_(self, stats: Any) -> None:
                    for audio in stats.audioPublishStats() or ():
                        if int(audio.trackType()) == 0:
                            self.owner.event_callback({
                                "type": "_aoq.audio_stats",
                                "bytes": int(audio.bytes()),
                                "bitrate": int(audio.bitrate()),
                                "encode_volume": int(audio.encodeVolume()),
                            })

                def onAudioDeviceStateChanged_(self, state: Any) -> None:
                    self.owner.event_callback({
                        "type": "_aoq.audio_device", "state": int(state.state()),
                        "reason": int(state.reason()),
                    })

                @objc.typedSelector(b"v@:q")
                def onAudioDeviceRouteChanged_(self, route_type: int) -> None:
                    self.owner.event_callback({
                        "type": "_aoq.audio_route", "route": int(route_type),
                    })

                def onAudioFileState_(self, _state: object) -> None:
                    return None

                def onLocalAudioVolumeIndication_(self, _volume: object) -> None:
                    return None

                def onVideoDeviceStateChanged_(self, _state: object) -> None:
                    return None

                def onDataMsg_(self, message: Any) -> None:
                    try:
                        payload = bytes(message.data()).decode("utf-8")
                        event: object = json.loads(payload)
                        if not isinstance(event, dict):
                            raise ValueError("AOQ Data Track 消息必须是 JSON 对象")
                        self.owner.event_callback(event)
                    except Exception as exc:
                        self.owner.event_callback({
                            "type": "_aoq.error", "code": -1,
                            "message": "AOQ Data Track 解析失败：" + str(exc),
                        })

                def onPlaybackAudioFrame_(self, _frame: Any) -> None:
                    self.owner.observe_playback_frame(_frame)

            _AOQ_DELEGATE_CLASS = AoqPythonDelegate

        self._classes["NSData"] = NSData
        self.delegate = _AOQ_DELEGATE_CLASS.alloc().init()
        self.delegate.owner = self

    def observe_playback_frame(self, frame: Any) -> None:
        """Only the explicitly selected output receives copied PCM frames."""
        if self._closed:
            return
        try:
            if bool(frame.autoGenMute()):
                return
        except Exception:
            # Older SDK builds may not expose autoGenMute. In that case the
            # callback still represents the best available playback receipt.
            pass
        if self.output is not None:
            try:
                size = int(frame.dataSize())
                if (int(frame.samplesPerSec()) != self.output.sample_rate
                        or int(frame.numOfChannels()) != 1
                        or int(frame.bytesPerSample()) != 2
                        or not 0 < size <= self.output.sample_rate * 2 // 5
                        or size != int(frame.numOfSamples()) * 2):
                    raise ValueError("AOQ 播放帧格式与输出设备不匹配")
                pointer = frame.dataPtr()
                if not isinstance(pointer, int) or pointer <= 0:
                    raise ValueError("AOQ 播放帧为空")
                # The SDK owns the pointer only for this callback's lifetime.
                pcm = ctypes.string_at(pointer, size)
                if len(pcm) != size:
                    raise ValueError("AOQ 播放帧长度无效")
                self.output.append_pcm(pcm)
                self.output_pcm_bytes += len(pcm)
            except Exception as exc:
                self.output_failed(str(exc))
                return
        self.last_playback_frame_at = time.monotonic()
        if not self._playback_observed:
            self._playback_observed = True
            self.playback_callback(True)

    def output_failed(self, message: str) -> None:
        if not self._closed and not self._output_error:
            self._output_error = True
            self.event_callback({"type": "_aoq.output_error", "message": message})

    def start(self, token: AoqToken, *, microphone: bool = True, playback: bool = True) -> None:
        if not self._active_lock.acquire(blocking=False):
            raise AoqUnavailable("AOQ 引擎正在被另一个会话使用")
        try:
            if type(self)._active:
                raise AoqUnavailable("AOQ 引擎正在被另一个会话使用")
            type(self)._active = True
            self._owns_singleton = True
        finally:
            self._active_lock.release()
        try:
            self._load()
            self.work_dir.mkdir(parents=True, exist_ok=True)
            create = self._classes["AoqCreateConfig"].alloc().init()
            create.setWorkDir_(str(self.work_dir))
            create.setEnableDumpAudio_(False)
            create.setExtras_("{}")
            engine_class = self._classes["AoqClientEngine"]
            self.engine = engine_class.createEngine_delegate_(create, self.delegate)
            if self.engine is None:
                raise AoqUnavailable("AOQ 引擎创建失败")
            self._start_audio_devices(
                microphone=microphone, playback=playback)
            self._configure_audio_codecs()
            # The qwen3.8 AOQ handshake requires media to remain closed until
            # the service acknowledges session.update with session.updated.
            self.enable_audio_send(False)
            result = int(self.engine.connect_(self._connect_config(token)))
            if result != 0:
                raise AoqUnavailable(f"AOQ connect 返回错误码 {result}")
        except BaseException:
            self.close()
            raise

    @property
    def version(self) -> str:
        engine_class = self._classes.get("AoqClientEngine")
        return str(engine_class.getVersion()) if engine_class is not None else ""

    def _configure_audio_codecs(self) -> None:
        for method in (self.engine.setAudioEncoderConfig_,
                       self.engine.setAudioDecoderConfig_):
            config = self._classes["AoqAudioCodecConfig"].alloc().init()
            config.setTrackType_(0)  # audio
            config.setCodecType_(2)  # Opus
            config.setSampleRate_(16000)
            config.setChannel_(1)
            config.setBitrate_(32000)
            result = int(method(config))
            if result != 0:
                raise AoqUnavailable(f"AOQ 音频编解码配置失败：{result}")

    def _connect_config(self, token: AoqToken) -> Any:
        config = self._classes["AoqConnectConfig"].alloc().init()
        config.setToken_(token.token)
        config.setSid_(token.sid)
        config.setCertFingerprint_(token.cert_fingerprint)
        config.setWorkspaceIdHash_(token.workspace_id_hash)
        endpoints = []
        for item in token.relay_endpoints:
            endpoint = self._classes["AoqRelayEndpoint"].alloc().init()
            endpoint.setRouteIndex_(item.route_index)
            endpoint.setEndpoint_(item.endpoint)
            endpoint.setPort_(item.port)
            endpoint.setTcpPort_(item.tcp_port)
            endpoints.append(endpoint)
        config.setRelayEndpoints_(endpoints)
        audio = self._classes["AoqTrackParam"].alloc().init()
        audio.setTrackType_(0)
        data = self._classes["AoqTrackParam"].alloc().init()
        data.setTrackType_(2)
        config.setPublishTracks_([audio, data])
        config.setSubscribeTracks_([audio, data])
        return config

    def _start_audio_devices(self, *, microphone: bool = True, playback: bool = True) -> None:
        if playback:
            if self.output_device:
                from boxagent.infrastructure.audio.output import DeviceOutput
                self.output = DeviceOutput(self.output_device, self.output_failed)
                self.event_callback({"type": "_aoq.output_selected", "device": self.output_device})
            config = self._classes["AoqAudioPlaybackConfig"].alloc().init()
            config.setIsExternal_(bool(self.output_device))
            config.setChannel_(1)
            result = int(self.engine.startAudioPlayer_(config))
            if result != 0:
                raise AoqUnavailable(f"AOQ 扬声器启动失败：{result}")
        if microphone and not self._try_start_external_microphone():
            config = self._classes["AoqAudioCaptureConfig"].alloc().init()
            config.setIsExternal_(False)
            config.setChannel_(1)
            result = int(self.engine.startAudioCapture_(config))
            if result != 0:
                raise AoqUnavailable(f"AOQ 麦克风启动失败：{result}")

        if playback:
            self.engine.setAudioFrameObserver_(self.delegate)
            observer = self._classes["AoqAudioObserverConfig"].alloc().init()
            observer.setSampleRate_(self.output.sample_rate if self.output is not None else 16000)
            observer.setChannels_(1)
            observer.setMode_(0)  # read-only
            result = int(self.engine.enableAudioFrameObserver_audioSource_config_(
                True, 3, observer))  # playback
            if result != 0:
                raise AoqUnavailable(f"AOQ 播放观察器启动失败：{result}")

    def _try_start_external_microphone(self) -> bool:
        if (
            "AoqAudioExternalStreamConfig" not in self._classes
            or "AoqAudioFrameData" not in self._classes
        ):
            return False
        decision = resolve_non_bluetooth_input_decision()
        if not decision.avoided_bluetooth or decision.device is None:
            return False
        device_name = decision.device.name
        from boxagent.infrastructure.audio.input import DeviceInput

        try:
            device_input = DeviceInput(
                device_name,
                self._push_external_input_pcm,
                self._external_input_failed,
                sample_rate=16000,
                frames_per_buffer=320,
            )
        except Exception as exc:
            self.event_callback({
                "type": "_aoq.input_fallback",
                "device": device_name,
                "reason": str(exc),
            })
            return False

        try:
            capture = self._classes["AoqAudioCaptureConfig"].alloc().init()
            capture.setIsExternal_(True)
            capture.setChannel_(1)
            result = int(self.engine.startAudioCapture_(capture))
            if result != 0:
                raise AoqUnavailable(f"AOQ 外部采集模式启动失败：{result}")

            ext = self._classes["AoqAudioExternalStreamConfig"].alloc().init()
            ext.setTrackType_(0)  # AoqTrackTypeAudio
            ext.setCodecType_(1)  # AoqEncoderTypeAudioPCM
            ext.setChannels_(1)
            ext.setSampleRate_(16000)
            ext.setPlayoutVolume_(0)  # Publish only; never loop mic back to headphones.
            ext.setPublishVolume_(100)
            ext.setMaxBufferDuration_(1000)
            ext.setEnable3A_(True)
            result = int(self.engine.addAudioExternalStream_config_(
                self._external_input_stream_id, ext))
            if result != 0:
                raise AoqUnavailable(f"AOQ 外部音频流添加失败：{result}")

            with self._input_lock:
                self.input = device_input
                self._external_input_active = True
                self._external_input_sequence = 0
            self.event_callback({
                "type": "_aoq.input_selected",
                "device": device_name,
                "avoided_bluetooth": True,
            })
            device_input.start()
            return True
        except BaseException:
            with contextlib.suppress(Exception):
                device_input.close()
            raise

    def _push_external_input_pcm(self, pcm: bytes) -> None:
        if not pcm or len(pcm) % 2:
            return
        with self._input_lock:
            if self._closed or not self._external_input_active or self.engine is None:
                return
            if not self._media_enabled:
                return
            self._external_input_sequence += 1
            sequence = self._external_input_sequence
            engine = self.engine
            frame_cls = self._classes["AoqAudioFrameData"]
            # Keep ctypes buffer alive across the Objective-C call because dataPtr is raw void*.
            buf = ctypes.create_string_buffer(pcm, len(pcm))
            frame = frame_cls.alloc().init()
            frame.setDataPtr_(ctypes.addressof(buf))
            frame.setDataSize_(len(pcm))
            frame.setNumOfSamples_(len(pcm) // 2)
            frame.setBytesPerSample_(2)
            frame.setNumOfChannels_(1)
            frame.setSamplesPerSec_(16000)
            frame.setPushSequence_(sequence)
            frame.setTimeStamp_(int(time.monotonic() * 1000))
            engine.pushAudioExternalStreamData_data_(self._external_input_stream_id, frame)

    def _external_input_failed(self, message: str) -> None:
        if not self._closed and not self._input_error:
            self._input_error = True
            self.event_callback({"type": "_aoq.warning", "code": -1, "message": message})

    def enable_audio_send(self, enabled: bool) -> None:
        if self.engine is None or self._closed:
            return
        result = int(self.engine.enableSendMediaStream_enable_(0, bool(enabled)))
        if result != 0:
            raise AoqUnavailable(f"AOQ 音频发送切换失败：{result}")
        self._media_enabled = bool(enabled)

    def send(self, message: dict[str, object]) -> None:
        if self.engine is None or self._closed:
            raise ConnectionError("AOQ 会话已关闭")
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        data = self._classes["NSData"].dataWithBytes_length_(payload, len(payload))
        packet = self._classes["AoqDataMsg"].alloc().init()
        packet.setData_(data)
        result = int(self.engine.sendDataMsg_(packet))
        if result != 0:
            raise ConnectionError(f"AOQ Data Track 发送失败：{result}")

    def append_audio(self, encoded: str) -> None:
        # AOQ downlink audio is delivered and rendered by the subscribed
        # native audio track. Data-track audio deltas must not be played twice.
        return None

    def interrupt(self) -> None:
        self.mark_playback_idle()
        if self.engine is not None and not self._closed:
            self.engine.interruptAudioPlayer_fadeMs_(0, 20)
        if self.output is not None:
            self.output.clear()

    def begin_playback(self) -> None:
        return None

    def mark_playback_idle(self) -> None:
        if self._playback_observed:
            self._playback_observed = False
            self.playback_callback(False)

    def close(self) -> None:
        with self._input_lock:
            if self._closed:
                return
            self._closed = True
            ext_input, self.input = self.input, None
            ext_active, self._external_input_active = self._external_input_active, False
        self.mark_playback_idle()
        if ext_input is not None:
            with contextlib.suppress(Exception):
                ext_input.close()
        engine, self.engine = self.engine, None
        if engine is not None:
            if self.output is not None:
                with contextlib.suppress(Exception):
                    engine.setAudioFrameObserver_(None)
            if ext_active:
                with contextlib.suppress(Exception):
                    engine.removeAudioExternalStream_(self._external_input_stream_id)
            for method in (engine.stopAudioCapture, engine.stopAudioPlayer,
                           engine.disconnect):
                with contextlib.suppress(Exception):
                    method()
        if self.output is not None:
            with contextlib.suppress(Exception):
                self.output.close()
            self.output = None
        if self._owns_singleton and "AoqClientEngine" in self._classes:
            with contextlib.suppress(Exception):
                self._classes["AoqClientEngine"].destroy()
        self.delegate = None
        if self._owns_singleton:
            with self._active_lock:
                type(self)._active = False
            self._owns_singleton = False


class _AoqAudioControl:
    def __init__(self, transport: AoqFramework) -> None:
        self.transport = transport

    def clear(self) -> None:
        self.transport.interrupt()

    def append(self, data: str) -> None:
        self.transport.append_audio(data)

    def close(self) -> None:
        self.transport.close()


class _TokenClientFactory(Protocol):
    def __call__(
        self, *, api_key: str | None, workspace_id: str, region: str
    ) -> AoqTokenClient: ...


class _NativeFactory(Protocol):
    def __call__(
        self,
        *,
        sdk_dir: Path,
        work_dir: Path,
        event_callback: Callable[[_WireEvent], None],
        playback_callback: Callable[[bool], None],
        output_device: str = "",
    ) -> AoqFramework: ...


class _NativeOutputOptions(TypedDict, total=False):
    output_device: str


class AoqRealtimeSession(QwenRealtimeSession):
    """Qwen Realtime session using AOQ media and data tracks."""

    def __init__(
        self,
        handle_tool: _ToolHandler,
        emit: _EventSink,
        *,
        workspace_id: str,
        region: str = "cn-beijing",
        sdk_dir: str | Path,
        work_dir: str | Path,
        token_client_factory: _TokenClientFactory = AoqTokenClient,
        native_factory: _NativeFactory = AoqFramework,
        connect_timeout: float = 30.0,
        output_device: str = "",
        **kwargs: Unpack[_RealtimeOptions],
    ) -> None:
        super().__init__(handle_tool, emit, **kwargs)
        self.workspace_id = workspace_id
        self.region = region
        self.sdk_dir = Path(sdk_dir)
        self.work_dir = Path(work_dir)
        self.token_client_factory = token_client_factory
        self.native_factory = native_factory
        self.connect_timeout = connect_timeout
        self.output_device = output_device
        self.transport: AoqFramework | None = None
        self.events: asyncio.Queue[_WireEvent] = asyncio.Queue()
        self.playback_finish_task: asyncio.Task[None] | None = None

    async def feed_image(self, image: str) -> bool:
        # Data-track images require audio in THIS turn. A server VAD receipt is
        # evidence of audio arrival; a timer after starting the device is not.
        if not self.microphone or not self.user_speaking:
            return False
        return await super().feed_image(image)

    def _enqueue_native(self, event: _WireEvent) -> None:
        if not self.closed:
            self.loop.call_soon_threadsafe(self.events.put_nowait, event)

    def _native_playback_changed(self, active: bool) -> None:
        if not self.closed:
            self.loop.call_soon_threadsafe(self.playback_changed, active)

    def _has_transport(self) -> bool:
        return self.transport is not None

    async def send(self, message: dict[str, object]) -> None:
        if self.closed or self.transport is None:
            raise ConnectionError("AOQ 会话已关闭")
        if message.get("type") == "input_audio_buffer.append":
            return
        if message.get("type") != "input_image_buffer.append":
            self.trace("client.request", request=message)
        self.transport.send(message)

    async def run(self) -> None:
        config = MODELS.get(self.model)
        if not config:
            raise ValueError("不支持的语音模型配置")
        self.loop = asyncio.get_running_loop()
        workers = []
        buffered = []
        try:
            client = self.token_client_factory(
                api_key=self.key, workspace_id=self.workspace_id,
                region=self.region)
            self.trace("transport.token_request", transport="aoq")
            token = await asyncio.to_thread(client.allocate, self.model)
            self.trace("transport.token_received", transport="aoq")
            options: _NativeOutputOptions = {}
            if self.output_device:
                options["output_device"] = self.output_device
            transport = self.native_factory(
                sdk_dir=self.sdk_dir, work_dir=self.work_dir,
                event_callback=self._enqueue_native,
                playback_callback=self._native_playback_changed,
                **options)
            self.transport = transport
            self.audio = _AoqAudioControl(transport)
            transport.start(
                token, microphone=self.microphone, playback=self.playback)
            self.trace("transport.connecting", transport="aoq")
            try:
                # Audio statistics must not reset the overall handshake deadline.
                async with asyncio.timeout(self.connect_timeout):
                    while True:
                        event = await self.events.get()
                        kind = event.get("type")
                        if kind == "_aoq.closed":
                            return
                        if kind == "_aoq.connection" and event.get("status") == 2:
                            break
                        if kind == "_aoq.connection" and event.get("status") in {0, 3}:
                            raise AoqUnavailable("AOQ 连接失败")
                        if kind == "_aoq.error":
                            raise AoqUnavailable(event.get("message") or "AOQ 连接失败")
                        if str(kind).startswith("_aoq."):
                            await self.receive(event)
                        else:
                            buffered.append(event)
            except TimeoutError as exc:
                raise AoqUnavailable("AOQ 服务器连接超时，请检查网络或代理后重试") from exc
            self.trace(
                "transport.connected", transport="aoq",
                sdk_version=getattr(self.transport, "version", ""),
                token_expires_in_seconds=token.expires_in_seconds)
            await self.send_session_update(config)
            workers.append(asyncio.create_task(self.guarded_delivery()))
            workers.append(asyncio.create_task(self.guarded_notifications()))
            for event in buffered:
                await self.receive(event)
            while not self.closed:
                event = await self.events.get()
                if event.get("type") == "_aoq.closed":
                    break
                await self.receive(event)
        finally:
            self.closed = True
            for notification_id in tuple(self.pending_notifications):
                self._dispatch_notification_event(
                    "delivery_interrupted", notification_id=notification_id,
                    error="realtime_connection_closed")
            self.pending_notifications.clear()
            await self.close_resources(workers)

    async def receive(self, event: _WireEvent) -> None:
        kind = event.get("type")
        if kind == "_aoq.output_selected":
            self.trace("transport.output_selected", transport="aoq", device=event.get("device"))
            return
        if kind == "_aoq.input_selected":
            self.trace(
                "transport.input_selected",
                transport="aoq",
                device=event.get("device"),
                avoided_bluetooth=event.get("avoided_bluetooth"),
            )
            return
        if kind == "_aoq.input_fallback":
            self.trace(
                "transport.input_fallback",
                transport="aoq",
                device=event.get("device"),
                reason=event.get("reason"),
            )
            return
        if kind == "_aoq.output_error":
            self.trace("transport.output_error", transport="aoq", message=event.get("message"))
            raise AoqUnavailable(event.get("message") or "桌宠独立扬声器播放失败")
        if kind == "session.updated" and self.transport:
            self.transport.enable_audio_send(self.microphone)
            await self.inject_history()
        if kind == "input_audio_buffer.speech_started":
            self.audio_input_ready.set()
        elif kind in {"input_audio_buffer.speech_stopped",
                      "input_audio_buffer.committed", "input_audio_buffer.cleared"}:
            self.audio_input_ready.clear()
        if kind == "response.audio.delta":
            self.trace(
                "transport.audio_delta", transport="aoq",
                encoded_bytes=len(str(event.get("delta") or "")))
        if kind == "_aoq.warning":
            self.trace("transport.warning", transport="aoq",
                       code=event.get("code"), message=event.get("message"))
            return
        if kind == "_aoq.audio_device":
            self.trace("transport.audio_device", transport="aoq", **{
                key: event.get(key) for key in ("state", "reason")})
            return
        if kind == "_aoq.audio_stats":
            self.trace("transport.audio_publish", transport="aoq",
                       bytes=event.get("bytes"), bitrate=event.get("bitrate"),
                       encode_volume=event.get("encode_volume"))
            return
        if kind == "_aoq.audio_route":
            self.trace("transport.audio_route", transport="aoq",
                       route=event.get("route"))
            return
        if kind == "_aoq.connection":
            status = event.get("status")
            self.trace("transport.connection", transport="aoq", status=status)
            if status in {0, 3} and not self.closed:
                # Let the lifecycle owner retry transient native transport
                # failures before exposing an error to the user.
                raise AoqUnavailable("AOQ 语音连接已断开")
            return
        if kind == "_aoq.error":
            self.trace("transport.error", transport="aoq",
                       code=event.get("code"), message=event.get("message"))
            if not self.closed:
                self.emit("voice.error", error=event.get("message") or "AOQ 语音服务错误")
            return
        if kind == "response.created" and self.transport:
            self.transport.begin_playback()
        if kind in {"response.audio.done", "response.done"} and self.transport:
            self._schedule_playback_idle(event.get("response_id") or
                                         (event.get("response") or {}).get("id"))
        await super().receive(event)
        # Media and data tracks are independent. If the first native playback
        # frame wins the race against response.created, acknowledge a queued
        # notification as soon as its response identity arrives.
        if kind == "response.created":
            response_id = event.get("response", {}).get("id")
            notification_id = (self.notification_responses.get(response_id)
                               if response_id not in self.cancelled_responses else None)
            # AOQ plays through its media track, so response.audio.delta may
            # never arrive. Bind the notification before the first native
            # frame as well as handling a frame that preceded response.created.
            self.playing_notification_id = notification_id
            if self.playing and self._game_playback_valid(response_id):
                self._lol_playback_started(response_id)
                if notification_id:
                    self.playing_notification_id = None
                    self._notification_playback_started(notification_id)

    async def feed_audio(self, _chunk: bytes) -> None:
        # Native capture/AEC is owned by AOQ.
        return None

    @property
    def playback_pending(self) -> bool:
        return (super().playback_pending or
                bool(self.playback_finish_task and not self.playback_finish_task.done()))

    def _schedule_playback_idle(self, response_id: str | None, delay: float = 1.0) -> None:
        """Allow AOQ's media track to deliver frames lagging data-track done."""
        if response_id and self.response_id != response_id:
            return
        if self.playback_finish_task:
            self.playback_finish_task.cancel()

        async def finish() -> None:
            await asyncio.sleep(delay)
            while not response_id or self.response_id == response_id:
                transport = self.transport
                if transport is None:
                    return
                quiet_for = time.monotonic() - getattr(transport, "last_playback_frame_at", 0.0)
                if quiet_for >= delay:
                    transport.mark_playback_idle()
                    return
                await asyncio.sleep(delay - quiet_for)

        self.playback_finish_task = asyncio.create_task(finish())
        self.playback_finish_task.add_done_callback(lambda _: self.speech_changed.set())

    async def close_resources(self, workers: Iterable[asyncio.Task[None]]) -> None:
        if self.playback_finish_task:
            self.playback_finish_task.cancel()
            workers = [*workers, self.playback_finish_task]
            self.playback_finish_task = None
        children = [*workers, *self.deliveries]
        for task in children:
            task.cancel()
        await asyncio.gather(*children, return_exceptions=True)
        if self.transport:
            self.transport.close()
        self.ws = None

    async def stop(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.transport:
            self.transport.interrupt()
            self.transport.close()
        self.events.put_nowait({"type": "_aoq.closed"})
