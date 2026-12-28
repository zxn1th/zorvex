import os
from contextlib import contextmanager
from memory.durable_files import locked_directory, write_private_file
import json
import re
import unicodedata
from datetime import datetime
from threading import RLock
from pathlib import Path
import sys


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR         = get_base_dir()
MEMORY_PATH      = BASE_DIR / "memory" / "long_term.json"
_lock            = RLock()
_forget_revision = 0
_history_erases_in_progress = 0
MAX_VALUE_LENGTH = 4096
MEMORY_CATEGORIES = frozenset({
    "identity", "preferences", "projects", "relationships", "wishes", "notes",
})


def _validate_memory(memory: dict) -> None:
    """Reject malformed writes before replacing the user's existing store."""
    if not isinstance(memory, dict):
        raise ValueError("Memory must be an object")
    for category in MEMORY_CATEGORIES:
        if category in memory and not isinstance(memory[category], dict):
            raise ValueError(f"Memory category {category} must be an object")
    if "sessions" in memory and not isinstance(memory["sessions"], list):
        raise ValueError("Memory sessions must be a list")


def validate_memory_update(memory_update: dict) -> None:
    """Facts cannot overwrite reserved session data or whole categories."""
    if not isinstance(memory_update, dict):
        raise ValueError("Memory update must be an object")
    for category, items in memory_update.items():
        if category not in MEMORY_CATEGORIES or not isinstance(items, dict):
            raise ValueError("Choose a valid memory category and a mapping of facts")
        for key, entry in items.items():
            if not isinstance(key, str) or not key.strip() or len(key) > 120:
                raise ValueError("Memory keys must contain 1–120 characters")
            value = entry.get("value") if isinstance(entry, dict) else entry
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Memory values must be nonempty text")
            if len(value) > MAX_VALUE_LENGTH:
                raise ValueError(f"Memory values must contain at most {MAX_VALUE_LENGTH} characters")


# Bound saved facts independently of the prompt and rotating session checkpoint.
# Reject growth at capacity so a new write can never evict an acknowledged fact.
MEMORY_MAX_CHARS = 1_000_000
PROMPT_CORE_CHARS = 900
PROMPT_INDEX_CHARS = 420
# Most entries any one category may contribute to the core block, so a person
# with forty stored preferences still gets their sister into the prompt.
PROMPT_MAX_PER_CATEGORY = 6

def _empty_memory() -> dict:
    return {
        "identity":      {},
        "preferences":   {},
        "projects":      {},
        "relationships": {},
        "wishes":        {},
        "notes":         {},
    }


class MemoryStorageError(RuntimeError):
    """Stored memory could not be read safely and must not be replaced."""


def _prepare_directory() -> None:
    if MEMORY_PATH.is_symlink() or MEMORY_PATH.parent.is_symlink():
        raise MemoryStorageError("Memory storage must not be a symbolic link")
    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        MEMORY_PATH.parent.chmod(0o700)


@contextmanager
def memory_transaction():
    """Serialize a read-modify-write across desktop, dashboard and worker processes."""
    with _lock:
        _prepare_directory()
        with locked_directory(MEMORY_PATH.parent):
            yield _read_memory()


def _read_memory() -> dict:
    """Refuse malformed or redirected storage before serving or changing facts."""
    _prepare_directory()
    if not MEMORY_PATH.exists():
        return _empty_memory()
    try:
        if os.name == "posix":
            MEMORY_PATH.chmod(0o600)
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("memory root must be a JSON object")
        for category in _empty_memory():
            if category not in data:
                data[category] = {}
            elif not isinstance(data[category], dict):
                raise ValueError(f"memory category {category} must be an object")
        if "sessions" in data and not isinstance(data["sessions"], list):
            raise ValueError("memory sessions must be a list")
        return data
    except (OSError, UnicodeError, ValueError) as exc:
        raise MemoryStorageError(
            f"Cannot read memory at {MEMORY_PATH}; the original file was preserved. "
            "Repair or move it before saving new memories."
        ) from exc


def load_memory(*, strict: bool = False) -> dict:
    with _lock:
        try:
            return _read_memory()
        except (MemoryStorageError, OSError) as e:
            if strict:
                raise
            print(f"[Memory] ⚠️ Load error: {e}")
            return _empty_memory()


def _fact_size(memory: dict) -> int:
    facts = {cat: memory[cat] for cat in MEMORY_CATEGORIES if cat in memory}
    return len(json.dumps(facts, ensure_ascii=False, separators=(",", ":")))


def _check_capacity(memory: dict) -> None:
    size = _fact_size(memory)
    if size > MEMORY_MAX_CHARS and size > _fact_size(_read_memory()):
        raise MemoryStorageError("Saved fact storage is full. Existing memories were preserved.")


def _write_memory(memory: dict) -> None:
    """Publish under memory_transaction after validating the existing snapshot."""
    write_private_file(MEMORY_PATH, json.dumps(memory, indent=2, ensure_ascii=False).encode("utf-8"))


def save_memory(memory: dict) -> None:
    _validate_memory(memory)
    with memory_transaction():
        _check_capacity(memory)
        _write_memory(memory)


def update_memory(memory_update: dict) -> dict:
    validate_memory_update(memory_update)
    if not memory_update:
        return load_memory(strict=True)
    with memory_transaction() as memory:
        changed = False
        today = datetime.now().strftime("%Y-%m-%d")
        for category, facts in memory_update.items():
            for key, entry in facts.items():
                value = entry["value"] if isinstance(entry, dict) else entry
                existing = memory[category].get(key)
                if not isinstance(existing, dict) or existing.get("value") != value:
                    memory[category][key] = {"value": value, "updated": today}
                    changed = True
        if changed:
            _check_capacity(memory)
            _write_memory(memory)
            print(f"[Memory] 💾 Saved: {list(memory_update.keys())}")
        return memory


def _entry_value(entry) -> str:
    """Accept both the {'value': ..., 'updated': ...} shape and a bare string,
    because early versions of the store wrote plain strings."""
    if isinstance(entry, dict):
        return str(entry.get("value", "") or "").strip()
    return str(entry or "").strip()


def _pretty(key: str) -> str:
    return key.replace("_", " ").strip()


# Identity is always in the prompt; these categories compete for the remaining
# budget by recency.
_CATEGORY_LABELS = {
    "preferences":   "Preferences",
    "projects":      "Active projects / goals",
    "relationships": "People in their life",
    "wishes":        "Wishes / plans",
    "notes":         "Notes",
}

_IDENTITY_FIELDS = ["name", "age", "birthday", "city", "job",
                    "language", "school", "nationality"]


def format_memory_for_prompt(memory: dict | None, *, topic: str = "") -> str:
    """Build the memory block that goes into the system prompt.

    This used to dump everything. It now sends three things:

      1. IDENTITY  - always, in full. It is small, and it is wrong for the
         assistant to have to look up your name.
      2. RECENT    - the most recently updated entries from every other
         category, up to PROMPT_CORE_CHARS. Recency is the cheapest useful
         relevance signal available without embeddings. When a topic is supplied,
         up to three lexical matches get first use of the same budget.
      3. AN INDEX  - the *keys* of everything else, values omitted.

    Point 3 is what makes recall work at all. A model cannot decide to look
    something up if it does not know the thing exists: with only points 1 and 2,
    "who is Ayse?" would get "I don't know" while ayse_sister sat on disk
    unread. The index costs a few hundred characters and turns recall from a
    gamble into a lookup.

    Net effect on latency: this block is SMALLER than the old full dump, so
    every session connects with fewer tokens. Occasionally the model spends one
    extra round trip on recall_memory - covered by the acknowledgment it
    already speaks before any slow step."""
    if not memory:
        return ""

    core_lines: list[str] = []
    identity_lines: list[tuple[str, str]] = []

    # 1. Identity - always, in full
    identity = memory.get("identity", {}) or {}
    for field in _IDENTITY_FIELDS:
        val = _entry_value(identity.get(field))
        if not val:
            continue
        if field == "language":
            # Labelled as an observation, not a setting. A bare "Language:
            # English" line written months ago reads like a standing order and
            # was one of the reasons a Turkish question came back in English.
            identity_lines.append((field,
                f"Has spoken to you in: {val} (an observation about the past — "
                f"always answer in the language of their CURRENT message)"))
        else:
            identity_lines.append((field, f"{field.title()}: {val}"))
    for key, entry in identity.items():
        if key in _IDENTITY_FIELDS:
            continue
        val = _entry_value(entry)
        if val:
            identity_lines.append((key, f"{_pretty(key).title()}: {val}"))

    # Identity used to bypass the prompt budget entirely. Keep the prioritized
    # facts, and index overflow for recall rather than silently dropping it or
    # making every conversation grow with the entire store.
    identity_overflow = []
    used = 0
    for key, line in identity_lines:
        if used + len(line) + 1 <= PROMPT_CORE_CHARS:
            core_lines.append(line)
            used += len(line) + 1
        else:
            identity_overflow.append(_pretty(key))

    # 2. Everything else, most recently updated first
    rest: list[tuple[str, str, str, str]] = []   # (updated, cat, key, value)
    for cat in _CATEGORY_LABELS:
        for key, entry in (memory.get(cat, {}) or {}).items():
            val = _entry_value(entry)
            if not val:
                continue
            updated = (entry.get("updated", "") if isinstance(entry, dict) else "") or "0000-00-00"
            rest.append((updated, cat, key, val))
    rest.sort(key=lambda t: t[0], reverse=True)
    if topic:
        from core.memory_recall import RecallQuery

        recall = RecallQuery(topic[:400], _recall_words, _RECALL_FILLER)
        matches = []
        for row in rest:
            updated, cat, key, val = row
            score = recall.score(cat, key, val, updated, topical=True)
            if score is not None:
                matches.append((score, row))
        matches.sort(key=lambda match: match[0], reverse=True)
        preferred = [row for _, row in matches[:3]]
        preferred_keys = {(cat, key) for _, cat, key, _ in preferred}
        rest = preferred + [row for row in rest if (row[1], row[2]) not in preferred_keys]

    used    = sum(len(l) + 1 for l in core_lines)
    shown: dict[str, list[str]] = {}
    overflow: dict[str, list[str]] = {"identity": identity_overflow}

    # Recency decides order, but no single category may take the whole budget.
    # Without the cap, someone with forty stored preferences gets a prompt that
    # is forty preferences and not one person's name — the categories that
    # matter most in conversation are also the ones that change least often, so
    # pure recency systematically buries them.
    per_cat_used: dict[str, int] = {}
    for _updated, cat, key, val in rest:
        line = f"  - {_pretty(key).title()}: {val}"
        if (per_cat_used.get(cat, 0) < PROMPT_MAX_PER_CATEGORY
                and used + len(line) + 1 <= PROMPT_CORE_CHARS):
            shown.setdefault(cat, []).append(line)
            per_cat_used[cat] = per_cat_used.get(cat, 0) + 1
            used += len(line) + 1
        else:
            overflow.setdefault(cat, []).append(_pretty(key))

    # The index is a table of contents, so it is interleaved across categories
    # rather than continuing in recency order. Sorted by recency it would list
    # twenty-four preferences before the first relationship, and the one entry
    # the index exists for — the old fact the model has no other way to know
    # about — would fall off the end.
    indexed: list[str] = []
    if overflow:
        cats  = [c for c in ("identity", *_CATEGORY_LABELS) if overflow.get(c)]
        cursor = {c: 0 for c in cats}
        while cats:
            for cat in list(cats):
                i = cursor[cat]
                if i >= len(overflow[cat]):
                    cats.remove(cat)
                    continue
                indexed.append(overflow[cat][i])
                cursor[cat] = i + 1

    for cat, label in _CATEGORY_LABELS.items():
        if shown.get(cat):
            core_lines.append("")
            core_lines.append(f"{label}:")
            core_lines.extend(shown[cat])

    if not core_lines and not indexed:
        return ""

    out = [
        "[WHAT YOU KNOW ABOUT THIS PERSON — use naturally, never recite like a list]",
        *core_lines,
    ]

    # 3. The index of what is on disk but not in this prompt
    if indexed:
        budget, names = PROMPT_INDEX_CHARS, []
        for n in indexed:
            if budget - len(n) - 2 < 0:
                break
            names.append(n)
            budget -= len(n) + 2
        if names:
            out.append("")
            out.append(
                "[ALSO REMEMBERED — values not shown here. Call recall_memory "
                "with a keyword to read any of these before saying you do not know]"
            )
            out.append(", ".join(names)
                       + (f" (+{len(indexed) - len(names)} more)"
                          if len(indexed) > len(names) else ""))

    return "\n".join(out) + "\n"


# ── Recall ────────────────────────────────────────────────────────────────────

_RECALL_FILLER = frozenset({
    "a", "about", "an", "and", "are", "did", "do", "does", "for", "from", "how", "i",
    "in", "is", "it", "me", "my", "of", "on", "or", "remember", "tell", "the",
    "to", "what", "where", "which", "who", "with", "you",
})
_CATEGORY_TERMS = {
    "identity": {"identity"}, "notes": {"note", "notes"},
    "preferences": {"preference", "preferences"}, "projects": {"project", "projects"},
    "relationships": {"relationship", "relationships"}, "wishes": {"wish", "wishes"},
}


def _recall_words(text: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"['’]s(?![^\W_])", "", normalized)
    # Combining marks can be part of a word even after normalization, for
    # example Devanagari vowel signs. A regex \w boundary would split them.
    return tuple("".join(char if char.isalnum() or unicodedata.category(char)[0] == "M"
                         else " " for char in normalized).split())


def _recall_score(query_terms: tuple[str, ...], keywords: tuple[str, ...],
                  keyword_set: set[str], cat: str, key: str,
                  value: str) -> tuple[bool, bool, int, int, int] | None:
    key_terms = _recall_words(key)
    exact_key = query_terms == key_terms or keywords == key_terms
    category_hits = keyword_set.intersection(_CATEGORY_TERMS.get(cat, (cat,)))
    category_query = len(keywords) == 1 and bool(category_hits)
    key_hits = keyword_set.intersection(key_terms)
    value_hits = keyword_set.intersection(_recall_words(value))
    if exact_key or category_query or key_hits or value_hits:
        return (exact_key, category_query, len(key_hits | value_hits | category_hits),
                len(key_hits), len(value_hits))
    return None


def search_memory(query: str, limit: int = 8, *, improved: bool = False) -> str:
    """Find stored facts matching `query`. Backs the recall_memory tool.

    An empty query is treated as "show me everything you know", capped - the
    model asks that when the user says "what do you remember about me?"."""
    # A damaged store is an availability error, not evidence that a fact was
    # forgotten. Let the tool boundary report it without destroying the file.
    with _lock:
        memory = _read_memory()
    query = (query or "").strip()
    query_terms = _recall_words(query)
    keywords = (query_terms if len(query_terms) <= 1 else
                tuple(word for word in query_terms if word not in _RECALL_FILLER))
    keyword_set = set(keywords)
    recall = None
    if query and improved:
        from core.memory_recall import RecallQuery

        recall = RecallQuery(query, _recall_words, _RECALL_FILLER)

    rows = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue                     # skip 'sessions', which is a list
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            if recall is not None:
                updated = entry.get("updated", "") if isinstance(entry, dict) else ""
                score = recall.score(cat, key, val, updated)
            else:
                score = (_recall_score(query_terms, keywords, keyword_set, cat, key, val)
                         if query else ())
            if score is not None:
                rows.append((score, cat, key, val))

    if not rows:
        return (f"Nothing stored about '{query}'." if query
                else "I have not stored anything about this person yet.")

    rows.sort(key=lambda row: row[2])
    rows.sort(key=lambda row: row[0], reverse=True)
    lines = [f"{cat}/{_pretty(key)}: {val}" for _, cat, key, val in rows[:max(1, limit)]]
    head  = (f"Stored facts matching '{query}':" if query
             else "Everything currently stored:")
    more  = (f"\n(+{len(rows) - len(lines)} more — search with a narrower keyword)"
             if len(rows) > len(lines) else "")
    return head + "\n" + "\n".join(lines) + more


def all_entries_for_ui(*, memory: dict | None = None) -> list[dict]:
    """Flat list for the memory panel: what Zorvex knows, and when it learned it.
    Sorted newest first so the panel opens on what changed most recently."""
    if memory is None:
        memory = load_memory()
    rows = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            rows.append({
                "category": cat,
                "key":      key,
                "value":    val,
                "updated":  (entry.get("updated", "") if isinstance(entry, dict) else ""),
            })
    rows.sort(key=lambda r: (r["updated"] or "0000-00-00"), reverse=True)
    return rows

def remember(key: str, value: str, category: str = "notes") -> str:
    valid = {"identity", "preferences", "projects", "relationships", "wishes", "notes"}
    if category not in valid:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def _session_excerpt(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def local_session_summary(turns: list[str], *, assistant_name: str = "Zorvex") -> str:
    """Keep recent requests and one associated reply as local historical context."""
    requests = []
    assistant_roles = {"assistant", "zorvex", assistant_name.casefold().strip()}
    assistant_roles.discard("")
    pending_request = None
    latest_reply = None
    for turn in turns:
        if not isinstance(turn, str):
            continue
        role, separator, body = turn.partition(":")
        if not separator:
            continue
        role = role.casefold().strip()
        if role != "user" and (role not in assistant_roles or pending_request is None):
            continue
        text = " ".join(body.split())
        words = " ".join(_recall_words(text))
        if role != "user":
            if not words or words in _SESSION_ASSISTANT_ACKNOWLEDGMENTS:
                continue
            if not _SESSION_CREDENTIALS.search(text):
                latest_reply = pending_request, text
            pending_request = None
            continue
        pending_request = None
        if _SESSION_CREDENTIALS.search(text):
            continue
        # Normalize conversational wrappers for classification while keeping the
        # user's wording in the output.
        words = re.sub(
            r"^(?:(?:can you|could you|would you|can we|please|zorvex|bestie|कृपया) )+",
            "", words,
        )
        words = re.sub(r"(?: (?:please|zorvex|bestie|कृपया))+$", "", words)
        if words and words not in _SESSION_ACKNOWLEDGMENTS:
            if not requests or requests[-1] != (text, words):
                requests.append((text, words))
            pending_request = len(requests) - 1
    if not requests:
        return ""

    last = len(requests) - 1
    latest, latest_words = requests[-1]
    previous = next((index for index in range(last - 1, -1, -1)
                     if requests[index][1] not in _SESSION_FOLLOWUPS), None)
    if previous is None and latest_words in _SESSION_FOLLOWUPS:
        return ""
    first = last if previous is None else previous
    subjects = [latest] if previous is None else [requests[previous][0], latest]
    summary = "Recent requests: " + "; ".join(_session_excerpt(text, 175) for text in subjects)
    if latest_reply is not None and latest_reply[0] >= first:
        summary += "\nEarlier assistant reply (historical, unverified): "
        reply_limit = min(235, SESSION_SUMMARY_MAX_CHARS - len(summary))
        summary += _session_excerpt(latest_reply[1], reply_limit)
    return summary


def _forget_normalise(value: str) -> str:
    return " ".join(_recall_words(value or ""))


def forget_matching(query: str, category: str = "") -> str:
    """Remove a saved fact and matching local transcript/event rows.

    Exact normalized phrases or all meaningful query words identify saved
    entries. The query itself and removed values are then purged from encrypted
    event history. Derived session summaries are invalidated as well.
    """
    global _forget_revision, _history_erases_in_progress
    query = str(query or "").strip()
    query_terms = tuple(word for word in _recall_words(query)
                        if word not in _RECALL_FILLER)
    query_norm = " ".join(query_terms)
    category = str(category or "").strip()
    if category and category not in MEMORY_CATEGORIES:
        category = ""

    needles = [query]
    removed = []
    changed = False
    with memory_transaction() as memory:
        for cat, items in memory.items():
            if cat == "sessions" or (category and cat != category) or not isinstance(items, dict):
                continue
            for key, entry in list(items.items()):
                value = _entry_value(entry)
                key_terms = tuple(_recall_words(key))
                value_terms = set(_recall_words(value))
                matches = bool(query_terms) and (
                    set(query_terms).issubset(set(key_terms))
                    or set(query_terms).issubset(value_terms)
                    or query_norm in _forget_normalise(key)
                    or query_norm in _forget_normalise(value)
                )
                if matches:
                    del items[key]
                    removed.append((cat, key, value))
                    changed = True

        # A summary can contain the fact even when there is no current fact row.
        had_summaries = "sessions" in memory
        memory.pop("sessions", None)
        changed = changed or had_summaries
        if changed:
            _write_memory(memory)
        # Invalidate a snapshot before scanning history. The corresponding
        # fact or summary may still be waiting to commit in another thread.
        if changed or query:
            _forget_revision += 1
        _history_erases_in_progress += 1

    for _cat, key, value in removed:
        needles.extend((key, value))
    history_error = False
    history_removed = 0
    compacted = True
    try:
        from memory.history import delete_matching_text
        history_removed, compacted = delete_matching_text(needles)
    except Exception as exc:
        # The saved fact has already been removed atomically. Surface the
        # incomplete history cleanup so it cannot be mistaken for full erasure.
        print(f"[Memory] Local history erase needs repair ({type(exc).__name__})")
        history_error = True
    finally:
        with _lock:
            _history_erases_in_progress -= 1

    if not removed and not history_removed and not had_summaries and not history_error:
        return "Nothing matching was stored locally."

    detail = (f"removed {len(removed)} saved fact(s) and {history_removed} matching "
              "local history record(s)")
    if history_error:
        return f"Partially forgotten: {detail}; encrypted history cleanup needs repair."
    if not compacted:
        return f"Partially forgotten: {detail}; SQLite could not compact erased pages."
    return f"Forgotten: {detail}."


def forget(key: str, category: str = "notes") -> str:
    """Forget an exact fact key from the visible memory panel."""
    return forget_matching(str(key or ""), category)


forget_memory = forget


# ── Session memory ─────────────────────────────────────────────────────────────

_SESSION_MAX = 3
SESSION_SUMMARY_MAX_CHARS = 650
_SESSION_ACKNOWLEDGMENTS = frozenset(" ".join(_recall_words(phrase)) for phrase in (
    "bye", "cool", "got it", "goodbye", "nice", "ok", "okay", "thanks", "thank you",
    "hello", "hi", "hey", "good morning", "good night", "नमस्ते", "धन्यवाद",
    "शुक्रिया", "ठीक है", "theek hai", "thik hai", "shukriya",
))
_SESSION_ASSISTANT_ACKNOWLEDGMENTS = _SESSION_ACKNOWLEDGMENTS | frozenset({
    "certainly", "i ll check", "i ll help", "let me check", "of course", "sure",
    "you re welcome", "ज़रूर", "जरूर",
})
_SESSION_CREDENTIALS = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----"
    r"|\b(?:sk-[A-Za-z0-9_-]{16,}|nvapi-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{12,}|AIza[A-Za-z0-9_-]{30,})\b"
    r"|\b(?:password|passphrase|(?:api|secret)[_ -]?key|client[_ -]?secret|"
    r"(?:access|refresh|bearer)[_ -]?token|verification[_ -]?code|otp)[\"'`]?\s*(?::|=|is\b)\s*\S",
    re.IGNORECASE,
)
_SESSION_FOLLOWUPS = frozenset(" ".join(_recall_words(phrase)) for phrase in (
    "continue", "do that", "do it", "go ahead", "go on", "keep going", "make it better",
    "same again", "that one", "this one", "try again", "yes", "yes please",
    "resume", "continue where we left off", "pick up where we left off",
    "continue from last time", "continue from our last conversation",
    "continue from the last conversation", "use our last conversation to continue",
    "use our last conversation and active projects to help me pick up where we left off",
    "what did we talk about last time", "what did we discuss last time",
    "what was our last conversation", "what were we working on last time",
    "recap our last conversation", "remind me what we discussed last time",
    "आगे बढ़ो", "जारी रखो", "वही", "हाँ", "हां", "फिर से", "कर दो",
    "वहीं से शुरू करो", "वहीं से जारी रखो", "जहाँ छोड़ा था वहीं से शुरू करो",
    "जहां से छोड़ा था वहीं से शुरू करो", "पिछली बातचीत से आगे बढ़ो",
    "पिछली बातचीत जारी रखो", "पिछली बातचीत से जारी रखो",
    "पिछली बार हमने क्या बात की थी", "पिछली बार हम किस पर काम कर रहे थे",
    "aage badho", "jaari rakho", "jari rakho", "wahi", "haan", "han", "kar do",
    "wahi se shuru karo", "jahan chhoda tha wahi se shuru karo",
    "pichli baar humne kya baat ki thi", "pichli baar kya baat hui thi",
))


def session_memory_revision() -> int:
    # Checking a snapshot must not block the audio loop behind disk I/O.
    # Writers compare again under the lock before committing.
    return _forget_revision


def _check_conversation_owner(authority) -> None:
    if authority is None:
        raise PermissionError("Owner authentication required")
    principal = authority.check(admin=True)
    if principal.profile != "zenith" or not principal.administrator:
        raise PermissionError("Owner authentication required")


def save_conversation_turns(records, *, authority, expected_revision: int) -> None:
    """Store accepted turns in the encrypted history shared by voice and text."""
    from memory.history import CONVERSATION_KINDS, record_batch

    records = [(kind, text) for kind, text in records
               if kind in CONVERSATION_KINDS and not _SESSION_CREDENTIALS.search(text)]
    if not records:
        return
    with _lock:
        if expected_revision != _forget_revision:
            return
        try:
            _check_conversation_owner(authority)
        except PermissionError:
            return
        record_batch(records)


def conversation_context(*, authority, max_chars: int = 7200) -> tuple[int, str]:
    """Build a small, read-only transcript excerpt from the owner's archive."""
    from memory.history import recent_conversation

    revision = session_memory_revision()
    _check_conversation_owner(authority)
    if _history_erases_in_progress:
        return revision, ""
    lines = []
    remaining = max_chars
    for role, stamp, text in recent_conversation():
        if not text.strip() or _SESSION_CREDENTIALS.search(text):
            continue
        if remaining < 100:
            break
        excerpt_limit = min(1800, remaining - 85)
        while True:
            line = json.dumps({"date": stamp[:10], "speaker": role,
                               "text": _session_excerpt(text, excerpt_limit)}, ensure_ascii=False)
            if len(line) <= remaining:
                break
            excerpt_limit = max(1, excerpt_limit // 2)
        lines.append(line)
        remaining -= len(line) + 1
    _check_conversation_owner(authority)
    if revision != session_memory_revision() or _history_erases_in_progress:
        return revision, ""
    return revision, "\n".join(reversed(lines))


def latest_session_summary(memory: dict, *, exclude_session_id: str | None = None) -> tuple[str, str] | None:
    """Read the most recent usable summary from an existing memory snapshot."""
    sessions = memory.get("sessions", [])
    if not isinstance(sessions, list):
        return None
    for row in reversed(sessions[-_SESSION_MAX:]):
        if isinstance(row, dict) and isinstance(row.get("summary"), str):
            if exclude_session_id is not None and row.get("session_id") == exclude_session_id:
                continue
            summary = row["summary"].strip()[:SESSION_SUMMARY_MAX_CHARS]
            if summary:
                return str(row.get("date") or "date unknown")[:12], summary
    return None


def recall_latest_session(*, exclude_session_id: str | None = None) -> str:
    with _lock:
        latest = latest_session_summary(_read_memory(), exclude_session_id=exclude_session_id)
    if latest is None:
        return "No saved conversation summary is available."
    date, summary = latest
    return f"Previous conversation ({date}): {summary}"


def save_session_summary(summary: str, language: str = "", *,
                         expected_revision: int | None = None,
                         session_id: str | None = None, sequence: int = 0) -> bool:
    """Persist one summary per identified session; callers without an ID append.

    A newer checkpoint replaces its session's prior entry. Sequence and forget
    revision checks run under the same lock as the atomic write.
    """
    summary = (summary or "").strip()
    if not summary:
        return False
    if session_id is not None and (
            not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 120
            or type(sequence) is not int or sequence < 0):
        raise ValueError("A checkpoint needs a session ID and a nonnegative sequence")
    entry: dict = {
        "date":    datetime.now().strftime("%Y-%m-%d"),
        "summary": summary[:SESSION_SUMMARY_MAX_CHARS],
    }
    if language:
        entry["language"] = language
    with memory_transaction() as memory:
        if expected_revision is not None and expected_revision != _forget_revision:
            return False
        sessions = memory.get("sessions", [])
        if session_id is not None:
            entry.update(session_id=session_id, sequence=sequence)
            for index, row in enumerate(sessions):
                if not isinstance(row, dict) or row.get("session_id") != session_id:
                    continue
                previous_sequence = row.get("sequence")
                if type(previous_sequence) is int and sequence <= previous_sequence:
                    return False
                if not language and isinstance(row.get("language"), str):
                    entry["language"] = row["language"]
                del sessions[index]
                break
        sessions.append(entry)
        memory["sessions"] = sessions[-_SESSION_MAX:]
        _write_memory(memory)
    return True


def pop_last_session() -> dict | None:
    """
    Return AND remove the most recent session entry.
    Calling this consumes the entry so it is never repeated in future briefings.
    """
    try:
        with memory_transaction() as memory:
            sessions = memory.get("sessions", [])
            if not sessions:
                return None
            entry = sessions.pop()
            _write_memory(memory)
            return entry
    except Exception as e:
        print(f"[Memory] ⚠️ pop_last_session error: {e}")
        return None
