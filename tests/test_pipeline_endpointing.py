from memory import config_manager
from scripts import benchmark_voice


def test_pipeline_endpointing_keeps_default_and_reduces_synthetic_cutoffs():
    baseline = benchmark_voice.benchmark()
    off = benchmark_voice.benchmark(adaptive_endpointing=False)
    assert off == baseline
    complete, pause, noise = benchmark_voice.benchmark(
        baseline=baseline, adaptive_endpointing=True)["turns"]
    assert complete["end_of_speech_to_endpoint_ms"] == 500
    assert complete["added_latency_ms"] < 0
    assert pause["false_cutoffs"] == 0
    assert len(pause["endpoints"]) == 1
    assert not pause["missed_endpoint"]
    assert noise["false_endpoints"] == 0


def test_pipeline_endpointing_flags_require_boolean_opt_in(monkeypatch):
    raw = {}
    monkeypatch.setattr(config_manager, "load_api_keys", lambda: raw.copy())
    monkeypatch.setattr(config_manager, "_save_flag", raw.__setitem__)
    assert config_manager.get_pipeline_endpointing() == {"adaptive": False, "neural": False}
    raw["pipeline_adaptive_endpointing"] = "false"
    assert not config_manager.get_pipeline_endpointing()["adaptive"]
    config_manager.save_pipeline_adaptive_endpointing(True)
    assert config_manager.get_pipeline_endpointing() == {"adaptive": True, "neural": False}
    config_manager.save_pipeline_neural_vad(True)
    assert config_manager.get_pipeline_endpointing() == {"adaptive": True, "neural": True}
