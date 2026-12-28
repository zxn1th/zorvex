import asyncio

from scripts.benchmark_voice_barge import _Fixture, _run_fixture, collect_barge_in


def test_tolerance_reduces_false_stops_without_increasing_misses():
    baseline = collect_barge_in()
    result = collect_barge_in(tolerate_acknowledgments=True)
    assert result == collect_barge_in(tolerate_acknowledgments=True)
    assert result["measurement"] == "synthetic"
    assert result["expected_non_interruptions"] == baseline["expected_non_interruptions"]
    assert result["expected_interruptions"] == baseline["expected_interruptions"]
    assert result["false_interrupts"] == 0 < baseline["false_interrupts"] == 1
    assert result["missed_interrupts"] == baseline["missed_interrupts"] == 1

    baseline_cases = {case["fixture"]: case for case in baseline["cases"]}
    cases = {case["fixture"]: case for case in result["cases"]}
    acknowledgment = cases["short_acknowledgment"]
    assert acknowledgment["stimulus_to_detector_decision_ms"] == 320
    assert acknowledgment["stimulus_to_simulated_stop_ms"] is None
    assert acknowledgment["acknowledgment_suppressed"]
    assert acknowledgment["scripted_recognizer_calls"] == 1

    sustained = cases["sustained_interrupt"]
    assert sustained["stimulus_to_simulated_stop_ms"] == 450
    assert sustained["added_interrupt_decision_ms"] == 120
    assert sustained["scripted_recognizer_calls"] == 0

    noisy = "sustained_interrupt_with_distorted_echo"
    assert cases[noisy]["stimulus_to_simulated_stop_ms"] == baseline_cases[noisy][
        "stimulus_to_simulated_stop_ms"
    ] == 790
    assert cases[noisy]["added_interrupt_decision_ms"] == 0


def test_an_intended_interrupt_as_short_as_an_acknowledgment_still_stops():
    result = asyncio.run(_run_fixture(
        _Fixture("short_stop_request", True, voice_blocks=19),
        tolerate_acknowledgments=True,
    ))
    assert result["stopped"]
    assert result["stimulus_to_detector_decision_ms"] == 320
    assert result["stimulus_to_simulated_stop_ms"] == 430
    assert result["scripted_recognizer_calls"] == 1
