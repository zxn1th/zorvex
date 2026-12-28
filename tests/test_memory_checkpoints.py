"""Verify bounded local continuity across abrupt process exits."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from core.authorization import Principal
from core.intelligence.retrieval import retrieve
from memory import history, memory_manager as memory


def test_checkpoint_survives_exit_in_fresh_process(tmp_path, monkeypatch):
    path = tmp_path / "memory" / "long_term.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    memory.remember("preferred_name", "Harshit", "identity")
    memory.save_session_summary("Older conversation")
    root = Path(__file__).resolve().parents[1]
    writer = """
import os, sys
from pathlib import Path
from memory import memory_manager as memory
memory.MEMORY_PATH = Path(sys.argv[1])
assert memory.save_session_summary(
    "Recent requests: prepare the release for Monday",
    "Hindi",
    session_id="current",
    sequence=1,
)
assert memory.save_session_summary(
    "Recent requests: prepare the release for Tuesday",
    session_id="current",
    sequence=2,
)
os._exit(0)
"""
    reader = """
import json, sys
from pathlib import Path
from memory import memory_manager as memory
memory.MEMORY_PATH = Path(sys.argv[1])
snapshot = memory.load_memory()
print(json.dumps({
    "latest": memory.latest_session_summary(snapshot),
    "identity": snapshot["identity"],
    "sessions": snapshot["sessions"],
}))
"""
    subprocess.run([sys.executable, "-c", writer, str(path)], cwd=root, check=True, timeout=10)
    result = subprocess.run([sys.executable, "-c", reader, str(path)], cwd=root, check=True,
                            text=True, capture_output=True, timeout=10)
    snapshot = json.loads(result.stdout)
    assert snapshot["latest"][1] == "Recent requests: prepare the release for Tuesday"
    assert snapshot["identity"]["preferred_name"]["value"] == "Harshit"
    assert [entry["summary"] for entry in snapshot["sessions"]] == [
        "Older conversation", "Recent requests: prepare the release for Tuesday",
    ]
    assert snapshot["sessions"][-1]["language"] == "Hindi"


def test_checkpoint_discards_out_of_order_and_duplicate_sequences(tmp_path, monkeypatch):
    path = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    for sequence, accepted in ((5, True), (3, False), (5, False), (7, True), (2, False)):
        assert memory.save_session_summary(
            f"Current request {sequence}", session_id="current", sequence=sequence,
        ) is accepted

    assert memory.latest_session_summary(memory.load_memory())[1] == "Current request 7"
    assert len(memory.load_memory()["sessions"]) == 1
    for previous in range(5):
        memory.save_session_summary(f"Another request {previous}", session_id=str(previous), sequence=1)
    sessions = memory.load_memory()["sessions"]
    assert [row["session_id"] for row in sessions] == ["2", "3", "4"]


def test_previous_conversation_can_skip_the_current_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    memory.save_session_summary("Legacy discussion about the beta release")
    memory.save_session_summary("Current discussion about telemetry", session_id="current", sequence=1)
    snapshot = memory.load_memory()
    assert memory.latest_session_summary(snapshot)[1] == "Current discussion about telemetry"
    assert (memory.latest_session_summary(snapshot, exclude_session_id="current")[1]
            == "Legacy discussion about the beta release")
    assert memory.recall_latest_session(exclude_session_id="current").endswith(
        "Legacy discussion about the beta release",
    )


def test_forget_invalidates_checkpoint_while_history_erase_is_in_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    deleting = Event()
    finish_delete = Event()

    def delete_history(_):
        deleting.set()
        assert finish_delete.wait(2)
        return 1, True

    monkeypatch.setattr(history, "delete_matching_text", delete_history)
    revision = memory.session_memory_revision()
    with ThreadPoolExecutor(max_workers=1) as worker:
        forget = worker.submit(memory.forget_matching, "private draft")
        try:
            assert deleting.wait(2)
            assert not memory.save_session_summary("private draft", expected_revision=revision,
                                                   session_id="current", sequence=1)
        finally:
            finish_delete.set()
        assert forget.result(timeout=2).startswith("Forgotten:")
    assert memory.latest_session_summary(memory.load_memory()) is None


@pytest.mark.parametrize("line", [
    "Thanks, Zorvex!",
    "नमस्ते!",
    "Could you pick up where we left off, please?",
    "Use our last conversation to continue",
    "Use our last conversation and active projects to help me pick up where we left off.",
    "What did we discuss last time?",
    "पिछली बार हमने क्या बात की थी?",
    "Pichli baar kya baat hui thi?",
    "जहाँ छोड़ा था वहीं से शुरू करो",
    "पिछली बातचीत से आगे बढ़ो",
    "Jahan chhoda tha wahi se shuru karo",
])
def test_greetings_and_generic_resume_are_not_new_tasks(line):
    assert memory.local_session_summary([f"User: {line}", "Zorvex: Okay."]) == ""


def test_hindi_resume_keeps_subject_and_never_claims_completion():
    summary = memory.local_session_summary([
        "User: सोमवार के लिए रिपोर्ट तैयार करो",
        "Zorvex: मैंने रिपोर्ट पूरी कर दी।",
        "User: कृपया पिछली बातचीत से आगे बढ़ो",
    ])
    assert summary.splitlines() == [
        "Recent requests: सोमवार के लिए रिपोर्ट तैयार करो; कृपया पिछली बातचीत से आगे बढ़ो",
        "Earlier assistant reply (historical, unverified): मैंने रिपोर्ट पूरी कर दी।",
    ]


def test_session_checkpoint_preserves_a_paired_reply_and_recent_request(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    summary = memory.local_session_summary([
        "Vex: Unsolicited launch reminder at 9 a.m.",
        "User: Compare the release plans.",
        "Vex: I'll check.",
        "Vex: We discussed releasing to the beta group first and enabling the flag on Tuesday.",
        "User: Thanks!",
        "Vex: You're welcome.",
        "User: Ask the QA team for their schedule.",
    ], assistant_name="Vex")
    assert summary.splitlines() == [
        "Recent requests: Compare the release plans.; Ask the QA team for their schedule.",
        "Earlier assistant reply (historical, unverified): We discussed releasing to the beta group first and enabling the flag on Tuesday.",
    ]
    assert memory.save_session_summary(summary, session_id="release", sequence=1)
    assert memory.latest_session_summary(memory.load_memory())[1] == summary


def test_session_checkpoint_skips_credential_replies_and_bounds_excerpts():
    for reply in ("The API key is example-credential-987654321.",
                  '{"client_secret": "example-credential-987654321"}'):
        summary = memory.local_session_summary([
            "User: Show where the workspace credentials are stored.",
            f"Assistant: {reply}",
        ])
        assert summary == "Recent requests: Show where the workspace credentials are stored."

    summary = memory.local_session_summary([
        f"User: {'Previous request details. ' * 20}",
        f"User: {'Latest request details. ' * 20}",
        f"Assistant: {'Discussed a distinct detail. ' * 20}",
    ])
    requests, reply = summary.splitlines()
    assert "Previous request details" in requests and "Latest request details" in requests
    assert reply.startswith("Earlier assistant reply (historical, unverified): Discussed a distinct detail.")
    assert summary.count("…") == 3
    assert len(summary) <= memory.SESSION_SUMMARY_MAX_CHARS


def test_owner_retrieval_ranks_late_and_legacy_facts_without_exposing_them_to_guest(
        tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    memory.save_memory({
        "notes": {f"note_{i}": {"value": f"Unrelated fact {i}"} for i in range(300)},
        "projects": {"release_target": "Project Marigold ships on Tuesday."},
    })
    owner = SimpleNamespace(check=lambda: Principal("zenith", True, True))
    results = retrieve(owner, None, "When does Marigold ship?")
    assert [row["id"] for row in results] == ["projects/release_target"]
    assert "Tuesday" in results[0]["text"]

    guest = SimpleNamespace(check=lambda: Principal("guest", False, False), token="guest")
    profiles = SimpleNamespace(iter_context_resources=lambda token: iter(()))
    assert retrieve(guest, profiles, "Marigold") == []


def test_parallel_processes_commit_every_fact_and_latest_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    root = Path(__file__).resolve().parents[1]
    writer = """
import os, sys, time
from pathlib import Path
from memory import memory_manager as m
m.MEMORY_PATH = Path(sys.argv[1])
number = int(sys.argv[2])
write = m._write_memory
def delayed(snapshot):
    time.sleep(.01)
    write(snapshot)
m._write_memory = delayed
for index in range(3):
    m.remember(f"fact_{number}_{index}", "committed")
    m.save_session_summary(f"summary {number}", session_id="shared", sequence=number)
os._exit(0)
"""
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda i: subprocess.run(
            [sys.executable, "-c", writer, str(path), str(i)], cwd=root, timeout=30,
            capture_output=True, text=True,
        ), range(5)))
    assert all(r.returncode == 0 for r in results), [r.stderr for r in results]
    snapshot = memory.load_memory(strict=True)
    assert len(snapshot["notes"]) == 15
    assert memory.latest_session_summary(snapshot)[1] == "summary 4"


def test_interrupted_replacement_leaves_previous_commit_available(tmp_path, monkeypatch):
    path = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    memory.remember("durable", "original")
    writer = """
import os, sys
from pathlib import Path
from memory import memory_manager as m, durable_files
m.MEMORY_PATH = Path(sys.argv[1])
durable_files.os.replace = lambda *args: os._exit(17)
m.remember("durable", "interrupted")
"""
    result = subprocess.run([sys.executable, "-c", writer, str(path)], timeout=10,
                            cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 17
    assert memory.load_memory(strict=True)["notes"]["durable"]["value"] == "original"
    memory.remember("durable", "following restart")
    assert "following restart" in memory.search_memory("durable")
    assert list(tmp_path.iterdir()) == [path]


def test_growth_limit_preserves_facts_and_allows_oversize_legacy_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    value = "Detailed steps " * 70
    memory.remember("value", value)
    memory.remember("other", "keep")
    original = path.read_bytes()
    monkeypatch.setattr(memory, "MEMORY_MAX_CHARS", 120)
    with pytest.raises(memory.MemoryStorageError, match="full"):
        memory.remember("overflow", "rejected")
    assert path.read_bytes() == original
    assert memory.save_session_summary("Recent requests: Friday delivery")
    snapshot = memory.load_memory(strict=True)
    assert snapshot["notes"]["value"]["value"] == value
    assert snapshot["notes"]["other"]["value"] == "keep"
    memory.remember("value", "shorter")
    assert memory.load_memory()["notes"]["value"]["value"] == "shorter"
    with pytest.raises(ValueError):
        memory.remember("long", "x" * (memory.MAX_VALUE_LENGTH + 1))


def test_strict_read_reports_damage_and_summary_omits_credentials(tmp_path, monkeypatch):
    path = tmp_path / "memory.json"
    path.write_text("{")
    monkeypatch.setattr(memory, "MEMORY_PATH", path)
    with pytest.raises(memory.MemoryStorageError):
        memory.load_memory(strict=True)
    result = memory.local_session_summary([
        "User: Plan tomorrow's launch",
        "User: My password is example-secret",
        "Assistant: I got the secret",
    ])
    assert result == "Recent requests: Plan tomorrow's launch"


def test_encrypted_history_recovers_committed_wal_after_immediate_exit(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    monkeypatch.setattr(history, "DB_PATH", path)
    writer = """
import os, sys
from pathlib import Path
from memory import history as h
h.DB_PATH = Path(sys.argv[1])
# Pin a read snapshot so the WAL is still live at the instant of exit.
with h.connect() as db:
    db.execute("BEGIN")
    db.execute("SELECT id FROM events").fetchall()
    h.record_batch([("user_transcript", "Which color?"), ("assistant_transcript", "Blue")])
    os._exit(0)
"""
    subprocess.run([sys.executable, "-c", writer, str(path)], timeout=15, check=True,
                   cwd=Path(__file__).resolve().parents[1])
    assert [(role, text) for role, _, text in history.recent_conversation()] == [
        ("Assistant", "Blue"), ("User", "Which color?"),
    ]
