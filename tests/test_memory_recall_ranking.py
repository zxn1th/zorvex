"""Measure lexical recall against fixture facts in a temporary store."""
from unittest.mock import Mock

import pytest

from memory import config_manager, history, memory_manager as memory


@pytest.fixture
def facts(tmp_path, monkeypatch):
    store = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", store)
    memory.save_memory({
        "identity": {"birthday": "14 May", "name": "Fixture Owner"},
        "projects": {"deploy_guide": "Use the canary channel", "database": "DuckDB"},
        "notes": {
            "a_festival": {"value": "Old venue", "updated": "2025-05-22"},
            "z_festival": {"value": "New venue", "updated": "2026-08-19"},
            "a_meeting": {"value": "Ordinary meeting", "updated": "2026-10-19"},
            "weekend": "Sports and dinner",
        },
        "relationships": {"friend": "Ayşe works with आशा", "z_meeting": "Family meeting"},
    })
    return store


def test_first_result_improves_from_one_of_six_to_six_of_six(facts):
    cases = [
        ("deployments", "projects/deploy guide:"),
        ("मेरा जन्मदिन कब है?", "identity/birthday:"),
        ("mera DB kaunsa hai?", "projects/database:"),
        ("festival", "notes/z festival:"),
        ("meeting", "relationships/z meeting:"),
        ("आशा", "relationships/friend:"),
    ]
    original = facts.read_bytes()
    for improved, expected in [(False, 1), (True, 6)]:
        hits = sum(fact in memory.search_memory(query, limit=1, improved=improved)
                   for query, fact in cases)
        assert hits == expected
    assert facts.read_bytes() == original


def test_improved_recall_prefers_exact_keys_and_matches_whole_words(facts):
    assert "identity/birthday: 14 May" in memory.search_memory("what's my bday?", limit=1, improved=True)
    assert "relationships/friend:" in memory.search_memory("AYŞE", improved=True)
    assert "projects/database:" in memory.search_memory("परियोजना", improved=True)
    for query in ("port", "आश", "----"):
        assert memory.search_memory(query, improved=True).startswith("Nothing stored")
    assert memory.search_memory("") == memory.search_memory("", improved=True)


def test_topic_promotes_three_facts_inside_existing_budget_without_writes():
    snapshot = {"identity": {"name": "Fixture Owner"},
                "notes": {f"recent_{i}": {"value": f"Recent unrelated {i}", "updated": "2026-01-01"}
                          for i in range(10)}}
    snapshot["notes"].update({f"orion_{i}": {"value": f"Retain fixture {i}", "updated": "2025-01-01"}
                              for i in range(5)})
    before = memory.format_memory_for_prompt(snapshot)
    changed = memory.format_memory_for_prompt(snapshot, topic="Show me my Orion notes.")
    assert before == memory.format_memory_for_prompt(snapshot, topic="unrelated moonlight")
    assert "Name: Fixture Owner" in changed
    assert before.count("Retain fixture") == 0
    assert changed.count("Retain fixture") == 3
    assert sum(line.startswith("  - ") for line in changed.splitlines()) == memory.PROMPT_MAX_PER_CATEGORY
    assert sum(len(line) + 1 for line in changed.splitlines() if line.startswith(("  - ", "Name:"))) <= 900
    assert len(changed.splitlines()[-1].split(" (+")[0]) <= memory.PROMPT_INDEX_CHARS
    assert "Orion 4: Retain" not in changed and "orion 4" in changed
    assert before == memory.format_memory_for_prompt(snapshot)


def test_alias_does_not_expand_forget_matching(facts, monkeypatch):
    delete_history = Mock(return_value=(0, True))
    monkeypatch.setattr(history, "delete_matching_text", delete_history)
    original = facts.read_bytes()
    assert "identity/birthday" in memory.search_memory("janmadin", improved=True)
    assert memory.forget_matching("janmadin", "identity") == "Nothing matching was stored locally."
    delete_history.assert_called_once_with(["janmadin"])
    assert facts.read_bytes() == original


def test_topic_recall_requires_an_explicit_boolean_setting(monkeypatch):
    store = {}
    save = Mock(side_effect=store.__setitem__)
    monkeypatch.setattr(config_manager, "load_api_keys", lambda: store)
    monkeypatch.setattr(config_manager, "_save_flag", save)
    assert not config_manager.get_topic_memory_recall_enabled()
    store["topic_memory_recall_enabled"] = "true"
    assert not config_manager.get_topic_memory_recall_enabled()
    config_manager.save_topic_memory_recall_enabled(True)
    save.assert_called_once_with("topic_memory_recall_enabled", True)
    assert config_manager.get_topic_memory_recall_enabled()
