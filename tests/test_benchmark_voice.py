import json
import wave

import pytest

from scripts import benchmark_voice as voice


def test_generated_voice_benchmark_is_repeatable_and_counts_early_endpoints():
    report = voice.benchmark()
    assert report == voice.benchmark()
    assert report["evidence"] == "synthetic"
    complete, pause, noise = report["turns"]
    assert complete["end_of_speech_to_endpoint_ms"] == 700
    assert complete["endpoint_to_first_audio_ms"] == 260
    assert complete["endpoints"][0]["pipeline_stages_ms"]["llm"] == voice.LLM_MS
    assert complete["added_latency_ms"] == 0
    assert pause["false_cutoffs"] == 1
    assert len(pause["endpoints"]) == 2
    assert pause["end_of_speech_to_endpoint_ms"] == 700
    assert noise["endpoints"] == []

    barge_in = report["barge_in"]
    cases = {case["fixture"]: case for case in barge_in["cases"]}
    assert barge_in["false_interrupts"] == 1
    assert barge_in["missed_interrupts"] == 1
    assert cases["echo_only"]["stopped"] is False
    assert cases["sustained_interrupt"]["stimulus_to_detector_decision_ms"] == 320
    assert cases["sustained_interrupt"]["stimulus_to_simulated_stop_ms"] == 330
    assert cases["sustained_interrupt_with_distorted_echo"]["stimulus_to_simulated_stop_ms"] == 790


def test_extra_endpoint_after_the_annotated_turn_is_counted():
    complete = voice.default_fixtures()[0]
    noisy = voice.Fixture("late_noise", complete.pcm + voice._silence(1000) + voice._speech(300),
                          complete.speech_end_ms)
    row = voice.benchmark((noisy,))["turns"][0]
    assert row["false_cutoffs"] == 0
    assert row["false_endpoints"] == 1
    assert row["end_of_speech_to_endpoint_ms"] == 700


def test_wav_cli_uses_annotation_and_compares_only_matching_audio(tmp_path):
    recording = tmp_path / "fixture.wav"
    with wave.open(str(recording), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(voice.default_fixtures()[0].pcm)
    output = tmp_path / "voice.json"
    args = ["--wav", str(recording), "--speech-end-ms", "800", "--output", str(output)]
    assert voice.main(args) == 0
    baseline = json.loads(output.read_text(encoding="utf-8"))
    row = baseline["turns"][0]
    assert row["input"] == "supplied WAV"
    assert row["evidence"] == "synthetic"
    assert row["end_of_speech_to_first_audio_ms"] == 960

    row["end_of_speech_to_first_audio_ms"] += 15
    fixtures = (voice.read_wav(recording, 800, name=row["name"]),)
    assert voice.benchmark(fixtures, baseline=baseline)["turns"][0]["added_latency_ms"] == -15
    row["input_sha256"] = "different fixture"
    assert voice.benchmark(fixtures, baseline=baseline)["turns"][0]["added_latency_ms"] is None

    with pytest.raises(ValueError, match="annotation must be inside"):
        voice.read_wav(recording, 801, name="outside")
