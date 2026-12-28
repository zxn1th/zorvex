"""Exercise the PCM byte contracts used by the actual microphone path."""
import threading
import types
import unittest
from unittest.mock import patch

import numpy as np

from core.echo import EchoGuard, band_energies
from core.barge_in import BargeInGate
from core.wake_word import WakeWordDetector
from core import audio_devices


class CapturePCMTests(unittest.TestCase):
    @staticmethod
    def tone(frequency, rate=16000, size=320):
        return (5000 * np.sin(2 * np.pi * frequency * np.arange(size) / rate)).astype("<i2")

    def test_echo_classifier_accepts_live_pcm_bytes(self):
        guard = EchoGuard()
        speaker = self.tone(500)
        user = self.tone(2200)
        guard.note_output(speaker, 16000, 0.5)
        for _ in range(20):
            self.assertFalse(guard.is_user_speech(speaker.tobytes(), 16000, 0.5))
        self.assertTrue(guard.is_user_speech(user.tobytes(), 16000, 0.5))

    def test_echo_fingerprint_matches_bytes_and_samples(self):
        speaker = self.tone(500)
        np.testing.assert_array_equal(
            band_energies(speaker.tobytes(), 16000), band_energies(speaker, 16000))
        # Ignore an incomplete trailing sample rather than losing the block.
        np.testing.assert_array_equal(
            band_energies(speaker.tobytes() + b"x", 16000), band_energies(speaker, 16000))

    def test_playback_without_an_echo_reference_cannot_confirm_interruption(self):
        guard = EchoGuard()
        user = self.tone(2200).tobytes()
        # At playback startup/reset there can be microphone noise before the
        # first reference arrives. That uncertainty must not stop the answer.
        for _ in range(30):
            self.assertFalse(guard.is_user_speech(
                user, 16000, 0.5, when=10.0, playback_active=True))
        self.assertTrue(guard.is_user_speech(user, 16000, 0.5, when=10.0))

    def test_stale_future_and_silent_references_cannot_confirm_interruption(self):
        user = self.tone(2200).tobytes()
        for reference, output_at in (
            (self.tone(500), 8.0),
            (self.tone(500), 11.0),
            (np.zeros(320, dtype="<i2"), 10.0),
        ):
            with self.subTest(output_at=output_at, silent=not reference.any()):
                guard = EchoGuard()
                guard.note_output(reference, 16000, 0.5, when=output_at)
                self.assertFalse(guard.is_user_speech(
                    user, 16000, 0.5, when=10.0, playback_active=True))

    def test_stale_output_cannot_calibrate_current_room_silence(self):
        guard = EchoGuard()
        guard.note_output(self.tone(500), 16000, 0.5, when=8.0)
        for _ in range(30):
            self.assertFalse(guard.is_user_speech(
                bytes(640), 16000, 0.0, when=10.0, playback_active=True))
        self.assertEqual(guard._residuals, [])

    def test_playback_reference_still_distinguishes_echo_from_another_voice(self):
        guard = EchoGuard()
        speaker = self.tone(500)
        guard.note_output(speaker, 16000, 0.5, when=10.0)
        for _ in range(20):
            self.assertFalse(guard.is_user_speech(
                speaker.tobytes(), 16000, 0.5, when=10.0, playback_active=True))
        self.assertTrue(guard.is_user_speech(
            self.tone(2200).tobytes(), 16000, 0.5, when=10.0, playback_active=True))

    def test_noisy_room_accepts_sustained_user_before_relearning(self):
        for rate, frames in ((16000, 320), (48000, 960), (16000, 1024)):
            with self.subTest(rate=rate, frames=frames):
                guard = EchoGuard()
                gate = BargeInGate()
                speaker = self.tone(500, rate=rate, size=frames)
                # A harmonic simulates speaker distortion: it survives the
                # output subtraction and establishes the noisy-room floor.
                room_echo = speaker + self.tone(1000, rate=rate, size=frames) // 2
                guard.note_output(speaker, rate, 0.5, when=10.0)
                for _ in range(20):
                    self.assertFalse(guard.is_user_speech(
                        room_echo.tobytes(), rate, 0.5,
                        when=10.0, playback_active=True))
                self.assertFalse(guard.reliable)
                user = self.tone(2200, rate=rate, size=frames).tobytes()
                # The old 28-block relearning limit reset 20 ms evidence at
                # 560 ms, preventing the 768 ms noisy-room gate from firing.
                required_frames = int(np.ceil(guard.required_duration_s * rate / frames))
                for index in range(required_frames):
                    speech = guard.is_user_speech(
                        user, rate, 0.5, when=10.0, playback_active=True)
                    self.assertTrue(speech)
                    accepted = gate.feed(user, speech, guard.required_duration_s, rate)
                    if index + 1 < required_frames:
                        self.assertIsNone(accepted)
                    else:
                        self.assertEqual(accepted, [user] * required_frames)

    def test_wake_detector_receives_live_pcm_bytes(self):
        detected = threading.Event()
        received = []

        class Model:
            def predict(self, samples):
                received.append(samples)
                return {"hey_jarvis": 0.9}

        detector = WakeWordDetector(detected.set)
        detector._model = Model()
        detector._running = True
        worker = threading.Thread(target=detector._loop, daemon=True)
        worker.start()
        samples = self.tone(500)
        try:
            detector.feed(samples.tobytes())
            self.assertTrue(detected.wait(1), "microphone PCM never reached wake inference")
            np.testing.assert_array_equal(received[0], samples)
        finally:
            detector.stop()
            worker.join(timeout=1)

    def test_wake_detector_copies_mutable_capture_buffer(self):
        detector = WakeWordDetector(lambda: None)
        detector._running = True
        samples = self.tone(500)
        capture = bytearray(samples.tobytes())
        detector.feed(capture)
        capture[:] = bytes(len(capture))
        np.testing.assert_array_equal(detector._queue.get_nowait(), samples)


class NativeRateDeviceTests(unittest.TestCase):
    def setUp(self):
        self.opened = []
        self.devices = [dict(name="Native microphone", max_input_channels=1,
                             max_output_channels=0, default_samplerate=48000, hostapi=0),
                        dict(name="Native speakers", max_input_channels=0,
                             max_output_channels=1, default_samplerate=48000, hostapi=0)]
        opened = self.opened

        class Stream:
            def __init__(self, **kwargs):
                if kwargs["samplerate"] != 48000:
                    raise RuntimeError("Invalid sample rate")
                self.options = kwargs
                self.closed = False
                self.written = b""
                opened.append(self)

            def start(self):
                callback = self.options.get("callback")
                if callback:
                    samples = np.full((16800, 1), -32768, dtype="<i2")
                    callback(samples, samples.size, None, None)

            def write(self, pcm):
                self.written += pcm

            def stop(self):
                pass

            def close(self):
                self.closed = True

        self.sounddevice = types.SimpleNamespace(
            InputStream=Stream, RawOutputStream=Stream,
            query_devices=lambda idx=None: self.devices if idx is None else self.devices[idx],
            query_hostapis=lambda: [{"name": "Core Audio"}],
            default=types.SimpleNamespace(device=(0, 1)))
        self.modules = patch.dict("sys.modules", {"sounddevice": self.sounddevice})
        self.modules.start()
        self.cache = patch.object(audio_devices, "_cache", None)
        self.cache.start()
        self.probes = patch.object(audio_devices, "_probe_results", {})
        self.probes.start()
        self.permission = patch.object(audio_devices, "_input_permission", return_value="authorized")
        self.permission.start()

    def tearDown(self):
        self.permission.stop()
        self.probes.stop()
        self.cache.stop()
        self.modules.stop()

    def test_native_only_devices_are_usable_and_resolve_by_name(self):
        for kind, idx in (("input", 0), ("output", 1)):
            self.assertTrue(audio_devices._usable(idx, kind))
            with patch.object(audio_devices, "list_devices", return_value=[]):
                self.assertEqual(audio_devices.resolve(self.devices[idx]["name"], kind), idx)
        self.assertTrue(all(stream.closed for stream in self.opened))

    def test_macos_discovery_and_name_resolution_do_not_open_any_stream(self):
        with patch.object(audio_devices.platform, "system", return_value="Darwin"):
            result = audio_devices._query()
            self.assertEqual(result, {"input": ["Native microphone"], "output": ["Native speakers"]})
            self.assertEqual(audio_devices.resolve("Native microphone", "input"), 0)
            self.assertEqual(audio_devices.resolve("Native speakers", "output"), 1)
            self.assertEqual(self.opened, [])

    def test_transport_probes_use_the_supported_rate(self):
        with patch.object(audio_devices.time, "sleep"):
            self.assertTrue(audio_devices._transport_works(0, "input", ("core audio", "input")))
        with patch.object(audio_devices.time, "monotonic", side_effect=[10.0, 10.6]):
            self.assertTrue(audio_devices._transport_works(1, "output", ("core audio", "output")))
        self.assertEqual(len(self.opened[-1].written), 48000 * 2 * 0.6)
        self.assertTrue(all(stream.closed for stream in self.opened))

    def test_input_diagnostic_uses_native_rate_and_measures_full_scale(self):
        with patch.object(audio_devices, "resolve", return_value=0), patch.object(audio_devices.time, "sleep"):
            result = audio_devices.measure_input("Native microphone")
        self.assertTrue(result["ok"])
        self.assertEqual(result["peak"], 32768)
        self.assertTrue(self.opened[-1].closed)

    def test_blocked_permission_keeps_devices_visible_without_opening_capture(self):
        self.devices[1]["max_output_channels"] = 0
        for permission in ("denied", "restricted", "pending", "not_determined", "unknown"):
            with self.subTest(permission=permission), patch.object(
                    audio_devices, "_input_permission", return_value=permission):
                result = audio_devices._query()
                self.assertEqual(result["input"], ["Native microphone"])
                with patch.object(audio_devices, "list_devices", return_value=result["input"]):
                    self.assertEqual(audio_devices.resolve("Native microphone", "input"), 0)
                self.assertEqual(self.opened, [])

    def test_input_diagnostic_reports_permission_instead_of_silent_capture(self):
        for permission in ("denied", "restricted", "pending", "not_determined"):
            with self.subTest(permission=permission), patch.object(
                    audio_devices, "_input_permission", return_value=permission):
                result = audio_devices.measure_input("Native microphone")
                self.assertFalse(result["ok"])
                self.assertEqual(result["permission"], permission)
                self.assertIn("microphone", result["verdict"])
                self.assertEqual(self.opened, [])

    def test_output_tone_uses_native_rate_and_duration(self):
        with patch.object(audio_devices, "resolve", return_value=1):
            result = audio_devices.play_tone("Native speakers", seconds=0.1)
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.opened[-1].written), 4800 * 2)
        self.assertTrue(self.opened[-1].closed)


if __name__ == "__main__":
    unittest.main()
