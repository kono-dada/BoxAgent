"""macOS CoreAudio input device discovery and Bluetooth-avoidance selection.

Used by realtime voice adapters on macOS so active calls never pull Bluetooth
headphones into HFP/SCO hands-free mode when a local wired or built-in mic is
available, while keeping non-Bluetooth defaults and macOS global settings intact.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_LOGGER = logging.getLogger(__name__)

_TIER2_TRANSPORTS: frozenset[str] = frozenset({
    "usb",
    "thunderbolt",
    "firewire",
    "pci",
    "displayport",
    "hdmi",
    "avb",
})

_TRANSPORT_LABELS: dict[int, str] = {
    0x626C7565: "bluetooth",     # 'blue'
    0x626C6561: "bluetooth",     # 'blea'
    0x626C746E: "builtin",       # 'bltn'
    0x75736220: "usb",           # 'usb '
    0x7468756E: "thunderbolt",   # 'thun'
    0x31333934: "firewire",      # '1394'
    0x70636920: "pci",           # 'pci '
    0x64707274: "displayport",   # 'dprt'
    0x68646D69: "hdmi",          # 'hdmi'
    0x65617662: "avb",           # 'eavb'
    0x63637764: "continuity",    # 'ccwd'
    0x6363776C: "continuity",    # 'ccwl'
    0x76697274: "virtual",       # 'virt'
    0x61676772: "aggregate",     # 'aggr'
    0x61697270: "airplay",       # 'airp'
}

_K_AUDIO_OBJECT_SYSTEM_OBJECT = 1
_K_AUDIO_OBJECT_UNKNOWN = 0
_K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL = 0x676C6F62   # 'glob'
_K_AUDIO_DEVICE_PROPERTY_SCOPE_INPUT = 0x696E7074    # 'inpt'
_K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN = 0

_K_AUDIO_HARDWARE_PROPERTY_DEVICES = 0x64657623              # 'dev#'
_K_AUDIO_HARDWARE_PROPERTY_DEFAULT_INPUT = 0x64496E20        # 'dIn '
_K_AUDIO_OBJECT_PROPERTY_NAME = 0x6C6E616D                   # 'lnam'
_K_AUDIO_DEVICE_PROPERTY_DEVICE_UID = 0x75696420             # 'uid '
_K_AUDIO_DEVICE_PROPERTY_TRANSPORT_TYPE = 0x7472616E         # 'tran'
_K_AUDIO_DEVICE_PROPERTY_IS_ALIVE = 0x6C69766E               # 'livn'
_K_AUDIO_DEVICE_PROPERTY_MUTE = 0x6D757465                   # 'mute'
_K_AUDIO_DEVICE_PROPERTY_STREAM_CONFIG = 0x736C6179          # 'slay'

_K_CF_STRING_ENCODING_UTF8 = 0x08000100


@dataclass(frozen=True)
class CoreAudioInputDevice:
    """Snapshot of one alive macOS CoreAudio device that has input channels."""

    device_id: int
    uid: str
    name: str
    transport: str
    is_default: bool = False
    is_muted: bool = False


@dataclass(frozen=True)
class InputDeviceDecision:
    """Outcome of applying the Bluetooth-avoidance policy to input devices."""

    device: CoreAudioInputDevice | None
    default_device: CoreAudioInputDevice | None
    avoided_bluetooth: bool
    reason: str


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


class _AudioBuffer(ctypes.Structure):
    _fields_ = [
        ("mNumberChannels", ctypes.c_uint32),
        ("mDataByteSize", ctypes.c_uint32),
        ("mData", ctypes.c_void_p),
    ]


class _AudioBufferListHeader(ctypes.Structure):
    _fields_ = [
        ("mNumberBuffers", ctypes.c_uint32),
        ("_padding", ctypes.c_uint32),
    ]


def transport_label(code: int) -> str:
    """Translate a CoreAudio 4-char transport code to a normalized transport name."""
    return _TRANSPORT_LABELS.get(code & 0xFFFFFFFF, "unknown")


def allow_bluetooth_input_env() -> bool:
    """Return True when the user explicitly opts into Bluetooth microphone capture."""
    raw = os.environ.get("BOXAGENT_VOICE_ALLOW_BLUETOOTH_INPUT", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def select_preferred_input_device(
    devices: Sequence[CoreAudioInputDevice], *, avoid_bluetooth: bool = True
) -> InputDeviceDecision:
    """Select an input device while avoiding Bluetooth default mics when possible.

    Never switches away from an existing non-Bluetooth default device. When the
    default input is Bluetooth, prefers unmuted built-in mics, then unmuted wired
    local mics (USB/Thunderbolt/etc.), then muted fallbacks in the same order,
    ignoring Continuity, virtual, aggregate, AirPlay, and unknown devices.
    """
    default_device = next((item for item in devices if item.is_default), None)
    if not avoid_bluetooth:
        return InputDeviceDecision(default_device, default_device, False, "allow_bluetooth")
    if default_device is None or default_device.transport != "bluetooth":
        return InputDeviceDecision(default_device, default_device, False, "default_non_bluetooth")

    tier1 = [item for item in devices if item.transport == "builtin"]
    tier2 = [item for item in devices if item.transport in _TIER2_TRANSPORTS]
    for pool in (
        [item for item in tier1 if not item.is_muted],
        [item for item in tier2 if not item.is_muted],
        tier1,
        tier2,
    ):
        if pool:
            return InputDeviceDecision(pool[0], default_device, True, "avoided_bluetooth")
    return InputDeviceDecision(default_device, default_device, False, "no_non_bluetooth_fallback")


def _load_macos_frameworks() -> tuple[Any, Any] | None:
    try:
        core_audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        core_foundation = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
    except OSError:
        return None

    addr_ptr = ctypes.POINTER(_AudioObjectPropertyAddress)
    u32_ptr = ctypes.POINTER(ctypes.c_uint32)

    core_audio.AudioObjectHasProperty.argtypes = [ctypes.c_uint32, addr_ptr]
    core_audio.AudioObjectHasProperty.restype = ctypes.c_uint8
    core_audio.AudioObjectGetPropertyDataSize.argtypes = [
        ctypes.c_uint32, addr_ptr, ctypes.c_uint32, ctypes.c_void_p, u32_ptr,
    ]
    core_audio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
    core_audio.AudioObjectGetPropertyData.argtypes = [
        ctypes.c_uint32, addr_ptr, ctypes.c_uint32, ctypes.c_void_p, u32_ptr, ctypes.c_void_p,
    ]
    core_audio.AudioObjectGetPropertyData.restype = ctypes.c_int32

    core_foundation.CFStringGetLength.argtypes = [ctypes.c_void_p]
    core_foundation.CFStringGetLength.restype = ctypes.c_long
    core_foundation.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, ctypes.c_uint32]
    core_foundation.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
    core_foundation.CFStringGetCString.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32,
    ]
    core_foundation.CFStringGetCString.restype = ctypes.c_uint8
    core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
    core_foundation.CFRelease.restype = None
    return core_audio, core_foundation


def _read_u32(
    core_audio: Any,
    object_id: int,
    selector: int,
    *,
    scope: int = _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
    element: int = _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
) -> int | None:
    address = _AudioObjectPropertyAddress(selector, scope, element)
    value = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    status = core_audio.AudioObjectGetPropertyData(
        ctypes.c_uint32(object_id),
        ctypes.byref(address),
        0,
        None,
        ctypes.byref(size),
        ctypes.byref(value),
    )
    return int(value.value) if status == 0 else None


def _read_cfstring(
    core_audio: Any, core_foundation: Any, object_id: int, selector: int
) -> str:
    address = _AudioObjectPropertyAddress(
        selector, _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL, _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN
    )
    cf_ref = ctypes.c_void_p(0)
    size = ctypes.c_uint32(ctypes.sizeof(cf_ref))
    status = core_audio.AudioObjectGetPropertyData(
        ctypes.c_uint32(object_id),
        ctypes.byref(address),
        0,
        None,
        ctypes.byref(size),
        ctypes.byref(cf_ref),
    )
    if status != 0 or not cf_ref.value:
        return ""
    try:
        length = int(core_foundation.CFStringGetLength(cf_ref))
        max_bytes = int(
            core_foundation.CFStringGetMaximumSizeForEncoding(length, _K_CF_STRING_ENCODING_UTF8)
        )
        buf = ctypes.create_string_buffer(max(max_bytes + 1, 64))
        if core_foundation.CFStringGetCString(
            cf_ref, buf, len(buf), _K_CF_STRING_ENCODING_UTF8
        ):
            return buf.value.decode("utf-8", "replace")
        return ""
    finally:
        core_foundation.CFRelease(cf_ref)


def _read_input_channels(core_audio: Any, device_id: int) -> int:
    address = _AudioObjectPropertyAddress(
        _K_AUDIO_DEVICE_PROPERTY_STREAM_CONFIG,
        _K_AUDIO_DEVICE_PROPERTY_SCOPE_INPUT,
        _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
    )
    size = ctypes.c_uint32(0)
    status = core_audio.AudioObjectGetPropertyDataSize(
        ctypes.c_uint32(device_id), ctypes.byref(address), 0, None, ctypes.byref(size)
    )
    header_size = ctypes.sizeof(_AudioBufferListHeader)
    buf_size = ctypes.sizeof(_AudioBuffer)
    if status != 0 or size.value < header_size:
        return 0
    raw = (ctypes.c_uint8 * size.value)()
    status = core_audio.AudioObjectGetPropertyData(
        ctypes.c_uint32(device_id),
        ctypes.byref(address),
        0,
        None,
        ctypes.byref(size),
        ctypes.byref(raw),
    )
    if status != 0:
        return 0
    header = _AudioBufferListHeader.from_buffer(raw)
    base = ctypes.addressof(raw)
    total = 0
    for idx in range(int(header.mNumberBuffers)):
        offset = header_size + idx * buf_size
        if offset + buf_size > size.value:
            break
        audio_buf = _AudioBuffer.from_address(base + offset)
        total += int(audio_buf.mNumberChannels)
    return total


def _is_input_muted(core_audio: Any, device_id: int) -> bool:
    for element in (_K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN, 1):
        address = _AudioObjectPropertyAddress(
            _K_AUDIO_DEVICE_PROPERTY_MUTE, _K_AUDIO_DEVICE_PROPERTY_SCOPE_INPUT, element
        )
        if not core_audio.AudioObjectHasProperty(ctypes.c_uint32(device_id), ctypes.byref(address)):
            continue
        val = _read_u32(
            core_audio,
            device_id,
            _K_AUDIO_DEVICE_PROPERTY_MUTE,
            scope=_K_AUDIO_DEVICE_PROPERTY_SCOPE_INPUT,
            element=element,
        )
        if val is not None:
            return val != 0
    return False


def enumerate_macos_input_devices() -> list[CoreAudioInputDevice]:
    """Enumerate alive macOS CoreAudio input devices without mutating system state."""
    if sys.platform != "darwin":
        return []
    frameworks = _load_macos_frameworks()
    if frameworks is None:
        return []
    core_audio, core_foundation = frameworks
    try:
        address = _AudioObjectPropertyAddress(
            _K_AUDIO_HARDWARE_PROPERTY_DEVICES,
            _K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
            _K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
        )
        size = ctypes.c_uint32(0)
        status = core_audio.AudioObjectGetPropertyDataSize(
            _K_AUDIO_OBJECT_SYSTEM_OBJECT, ctypes.byref(address), 0, None, ctypes.byref(size)
        )
        unit = ctypes.sizeof(ctypes.c_uint32)
        if status != 0 or size.value < unit:
            return []
        count = int(size.value) // unit
        device_ids = (ctypes.c_uint32 * count)()
        status = core_audio.AudioObjectGetPropertyData(
            _K_AUDIO_OBJECT_SYSTEM_OBJECT,
            ctypes.byref(address),
            0,
            None,
            ctypes.byref(size),
            ctypes.byref(device_ids),
        )
        if status != 0:
            return []
        default_id = _read_u32(
            core_audio, _K_AUDIO_OBJECT_SYSTEM_OBJECT, _K_AUDIO_HARDWARE_PROPERTY_DEFAULT_INPUT
        )
        if default_id is None:
            default_id = _K_AUDIO_OBJECT_UNKNOWN

        devices: list[CoreAudioInputDevice] = []
        for raw_id in device_ids:
            device_id = int(raw_id)
            if device_id == _K_AUDIO_OBJECT_UNKNOWN:
                continue
            if (_read_u32(core_audio, device_id, _K_AUDIO_DEVICE_PROPERTY_IS_ALIVE) or 0) == 0:
                continue
            if _read_input_channels(core_audio, device_id) <= 0:
                continue
            transport_code = (
                _read_u32(core_audio, device_id, _K_AUDIO_DEVICE_PROPERTY_TRANSPORT_TYPE) or 0
            )
            name = _read_cfstring(
                core_audio, core_foundation, device_id, _K_AUDIO_OBJECT_PROPERTY_NAME
            )
            uid = _read_cfstring(
                core_audio, core_foundation, device_id, _K_AUDIO_DEVICE_PROPERTY_DEVICE_UID
            )
            devices.append(
                CoreAudioInputDevice(
                    device_id=device_id,
                    uid=uid,
                    name=name,
                    transport=transport_label(transport_code),
                    is_default=(device_id == default_id),
                    is_muted=_is_input_muted(core_audio, device_id),
                )
            )
        return devices
    except Exception as exc:
        _LOGGER.warning("CoreAudio 输入设备枚举失败，回退默认设备：%s", exc)
        return []


def resolve_non_bluetooth_input_decision(
    *, platform: str | None = None, allow_bluetooth: bool | None = None
) -> InputDeviceDecision:
    """Resolve whether realtime voice capture should override a Bluetooth default mic."""
    if (platform or sys.platform) != "darwin":
        return InputDeviceDecision(None, None, False, "non_darwin")
    avoid = not (allow_bluetooth_input_env() if allow_bluetooth is None else allow_bluetooth)
    return select_preferred_input_device(enumerate_macos_input_devices(), avoid_bluetooth=avoid)


def find_pyaudio_input_device_index(audio: Any, device_name: str) -> int | None:
    """Resolve an unambiguous PortAudio input device index by CoreAudio device name."""
    target = device_name.strip()
    if not target:
        return None
    count = int(audio.get_device_count())
    exact: list[int] = []
    fuzzy: list[int] = []
    for index in range(count):
        info = audio.get_device_info_by_index(index)
        if int(info.get("maxInputChannels", 0)) <= 0:
            continue
        name = str(info.get("name", ""))
        if name == device_name:
            exact.append(index)
        elif name.strip().casefold() == target.casefold():
            fuzzy.append(index)
    if len(exact) == 1:
        return exact[0]
    if not exact and len(fuzzy) == 1:
        return fuzzy[0]
    return None


def resolve_pyaudio_input_device(
    audio: Any, *, platform: str | None = None, allow_bluetooth: bool | None = None
) -> tuple[int | None, InputDeviceDecision]:
    """Return ``(input_device_index, decision)`` for PortAudio input streams."""
    decision = resolve_non_bluetooth_input_decision(
        platform=platform, allow_bluetooth=allow_bluetooth
    )
    if not decision.avoided_bluetooth or decision.device is None:
        return None, decision
    index = find_pyaudio_input_device_index(audio, decision.device.name)
    return index, decision
