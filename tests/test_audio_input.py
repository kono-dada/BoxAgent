"""Tests for macOS CoreAudio Bluetooth mic avoidance in realtime voice adapters."""

from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

from boxagent.infrastructure.audio.input import DeviceInput
from boxagent.infrastructure.audio.input_selection import (
    CoreAudioInputDevice,
    InputDeviceDecision,
    find_pyaudio_input_device_index,
    resolve_non_bluetooth_input_decision,
    resolve_pyaudio_input_device,
    select_preferred_input_device,
)
from boxagent.infrastructure.audio.pyaudio import AudioIO


class InputSelectionPolicyTests(unittest.TestCase):
    def test_bluetooth_default_prefers_unmuted_builtin_over_wired_and_excluded(self) -> None:
        devices = [
            CoreAudioInputDevice(10, "bt-uid", "AirPods Pro", "bluetooth", is_default=True),
            CoreAudioInputDevice(20, "cc-uid", "LeonIphone", "continuity"),
            CoreAudioInputDevice(30, "vt-uid", "BlackHole 2ch", "virtual"),
            CoreAudioInputDevice(40, "ag-uid", "Aggregate", "aggregate"),
            CoreAudioInputDevice(50, "ap-uid", "AirPlay", "airplay"),
            CoreAudioInputDevice(60, "un-uid", "Unknown", "unknown"),
            CoreAudioInputDevice(70, "usb-uid", "EarPods", "usb"),
            CoreAudioInputDevice(80, "bltn-uid", "MacBook Air麦克风", "builtin"),
        ]
        decision = select_preferred_input_device(devices)
        self.assertTrue(decision.avoided_bluetooth)
        self.assertEqual(decision.reason, "avoided_bluetooth")
        assert decision.device is not None
        self.assertEqual(decision.device.name, "MacBook Air麦克风")

    def test_bluetooth_default_prefers_unmuted_usb_over_muted_builtin(self) -> None:
        devices = [
            CoreAudioInputDevice(10, "bt-uid", "AirPods Pro", "bluetooth", is_default=True),
            CoreAudioInputDevice(70, "usb-uid", "EarPods", "usb", is_muted=False),
            CoreAudioInputDevice(80, "bltn-uid", "MacBook Air麦克风", "builtin", is_muted=True),
        ]
        decision = select_preferred_input_device(devices)
        self.assertTrue(decision.avoided_bluetooth)
        assert decision.device is not None
        self.assertEqual(decision.device.name, "EarPods")

    def test_muted_builtin_is_used_when_no_unmuted_safe_device_exists(self) -> None:
        devices = [
            CoreAudioInputDevice(10, "bt-uid", "AirPods Pro", "bluetooth", is_default=True),
            CoreAudioInputDevice(20, "cc-uid", "LeonIphone", "continuity"),
            CoreAudioInputDevice(80, "bltn-uid", "MacBook Air麦克风", "builtin", is_muted=True),
        ]
        decision = select_preferred_input_device(devices)
        self.assertTrue(decision.avoided_bluetooth)
        assert decision.device is not None
        self.assertEqual(decision.device.name, "MacBook Air麦克风")

    def test_non_bluetooth_default_is_kept_untouched(self) -> None:
        devices = [
            CoreAudioInputDevice(70, "usb-uid", "EarPods", "usb", is_default=True),
            CoreAudioInputDevice(80, "bltn-uid", "MacBook Air麦克风", "builtin"),
        ]
        decision = select_preferred_input_device(devices)
        self.assertFalse(decision.avoided_bluetooth)
        self.assertEqual(decision.reason, "default_non_bluetooth")
        assert decision.device is not None
        self.assertEqual(decision.device.name, "EarPods")

    def test_bluetooth_default_without_safe_fallback_keeps_default(self) -> None:
        devices = [
            CoreAudioInputDevice(10, "bt-uid", "AirPods Pro", "bluetooth", is_default=True),
            CoreAudioInputDevice(20, "cc-uid", "LeonIphone", "continuity"),
            CoreAudioInputDevice(30, "vt-uid", "BlackHole 2ch", "virtual"),
        ]
        decision = select_preferred_input_device(devices)
        self.assertFalse(decision.avoided_bluetooth)
        self.assertEqual(decision.reason, "no_non_bluetooth_fallback")
        assert decision.device is not None
        self.assertEqual(decision.device.name, "AirPods Pro")

    def test_env_opt_out_allows_bluetooth_input(self) -> None:
        devices = [
            CoreAudioInputDevice(10, "bt-uid", "AirPods Pro", "bluetooth", is_default=True),
            CoreAudioInputDevice(80, "bltn-uid", "MacBook Air麦克风", "builtin"),
        ]
        with patch.dict(os.environ, {"BOXAGENT_VOICE_ALLOW_BLUETOOTH_INPUT": "1"}), patch(
            "boxagent.infrastructure.audio.input_selection.enumerate_macos_input_devices",
            return_value=devices,
        ):
            decision = resolve_non_bluetooth_input_decision(platform="darwin")
        self.assertFalse(decision.avoided_bluetooth)
        self.assertEqual(decision.reason, "allow_bluetooth")

    def test_non_darwin_never_overrides(self) -> None:
        decision = resolve_non_bluetooth_input_decision(platform="linux")
        self.assertFalse(decision.avoided_bluetooth)
        self.assertEqual(decision.reason, "non_darwin")


class PyAudioIndexLookupTests(unittest.TestCase):
    def test_matches_exact_stripped_and_rejects_ambiguous_or_missing(self) -> None:
        audio = Mock()
        audio.get_device_count.return_value = 4
        audio.get_device_info_by_index.side_effect = lambda index: [
            {"name": "MacBook Air麦克风", "maxInputChannels": 0},
            {"name": "MacBook Air麦克风", "maxInputChannels": 1},
            {"name": " EarPods ", "maxInputChannels": 1},
            {"name": "Dup Mic", "maxInputChannels": 1},
        ][index]
        self.assertEqual(find_pyaudio_input_device_index(audio, "MacBook Air麦克风"), 1)
        self.assertEqual(find_pyaudio_input_device_index(audio, "EarPods"), 2)
        self.assertIsNone(find_pyaudio_input_device_index(audio, "Missing"))

        audio.get_device_count.return_value = 2
        audio.get_device_info_by_index.side_effect = lambda _index: {
            "name": "Dup Mic",
            "maxInputChannels": 1,
        }
        self.assertIsNone(find_pyaudio_input_device_index(audio, "Dup Mic"))


class AudioIOBluetoothAvoidanceTests(unittest.TestCase):
    def test_audio_io_opens_non_bluetooth_device_when_default_is_bluetooth(self) -> None:
        audio = Mock()
        audio.open.side_effect = [Mock(), Mock()]
        bt = CoreAudioInputDevice(10, "bt", "AirPods Pro", "bluetooth", is_default=True)
        decision = InputDeviceDecision(
            device=CoreAudioInputDevice(80, "bltn", "MacBook Air麦克风", "builtin"),
            default_device=bt,
            avoided_bluetooth=True,
            reason="avoided_bluetooth",
        )
        with (
            patch("boxagent.infrastructure.audio.pyaudio.pyaudio.PyAudio", return_value=audio),
            patch(
                "boxagent.infrastructure.audio.pyaudio.resolve_pyaudio_input_device",
                return_value=(3, decision),
            ),
        ):
            io = AudioIO(lambda _playing: None, microphone=True, playback=True)
            io.close()

        self.assertTrue(io.avoided_bluetooth_input)
        self.assertEqual(io.input_device_name, "MacBook Air麦克风")
        mic_kwargs = audio.open.call_args_list[0].kwargs
        self.assertEqual(mic_kwargs["input_device_index"], 3)

    def test_audio_io_falls_back_to_default_if_explicit_index_open_fails(self) -> None:
        audio = Mock()
        audio.open.side_effect = [OSError("busy"), Mock(), Mock()]
        bt = CoreAudioInputDevice(10, "bt", "AirPods Pro", "bluetooth", is_default=True)
        decision = InputDeviceDecision(
            device=CoreAudioInputDevice(80, "bltn", "MacBook Air麦克风", "builtin"),
            default_device=bt,
            avoided_bluetooth=True,
            reason="avoided_bluetooth",
        )
        with (
            patch("boxagent.infrastructure.audio.pyaudio.pyaudio.PyAudio", return_value=audio),
            patch(
                "boxagent.infrastructure.audio.pyaudio.resolve_pyaudio_input_device",
                return_value=(3, decision),
            ),
        ):
            io = AudioIO(lambda _playing: None, microphone=True, playback=True)
            io.close()

        self.assertFalse(io.avoided_bluetooth_input)
        self.assertIsNone(io.input_device_name)
        fallback_kwargs = audio.open.call_args_list[1].kwargs
        self.assertNotIn("input_device_index", fallback_kwargs)

    def test_resolve_pyaudio_input_device_omits_index_when_not_avoided(self) -> None:
        audio = Mock()
        bltn = CoreAudioInputDevice(
            80, "bltn", "MacBook Air麦克风", "builtin", is_default=True
        )
        decision = InputDeviceDecision(
            device=bltn,
            default_device=bltn,
            avoided_bluetooth=False,
            reason="default_non_bluetooth",
        )
        with patch(
            "boxagent.infrastructure.audio.input_selection.resolve_non_bluetooth_input_decision",
            return_value=decision,
        ):
            index, got = resolve_pyaudio_input_device(audio)
        self.assertIsNone(index)
        self.assertEqual(got, decision)
        audio.get_device_count.assert_not_called()


class DeviceInputTests(unittest.TestCase):
    def test_device_input_reads_frames_reports_error_once_and_closes_idempotently(self) -> None:
        audio = Mock()
        audio.get_device_count.return_value = 2
        audio.get_device_info_by_index.side_effect = lambda index: [
            {"name": "AirPods Pro", "maxInputChannels": 1},
            {"name": "MacBook Air麦克风", "maxInputChannels": 1},
        ][index]
        stream = Mock()
        stream.read.side_effect = [b"\x01\x02" * 320, OSError("disconnected")]
        audio.open.return_value = stream
        frames: list[bytes] = []
        errors: list[str] = []

        with patch("boxagent.infrastructure.audio.input.pyaudio.PyAudio", return_value=audio):
            device_input = DeviceInput(
                "MacBook Air麦克风", frames.append, errors.append
            )
            device_input.start()
            assert device_input._thread is not None
            device_input._thread.join(timeout=1.0)
            device_input.close()
            device_input.close()

        open_kwargs = audio.open.call_args.kwargs
        self.assertEqual(open_kwargs["input_device_index"], 1)
        self.assertTrue(open_kwargs["input"])
        self.assertFalse(open_kwargs["output"])
        self.assertEqual(open_kwargs["rate"], 16000)
        self.assertEqual(open_kwargs["frames_per_buffer"], 320)
        audio.get_default_input_device_info.assert_not_called()
        self.assertEqual(frames, [b"\x01\x02" * 320])
        self.assertEqual(len(errors), 1)
        self.assertIn("读取失败", errors[0])
        stream.close.assert_called_once()
        audio.terminate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
