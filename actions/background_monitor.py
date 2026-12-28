"""
BackgroundMonitor — user-configured topic watching.
Checks DDG news once per day per topic; alerts Zorvex when a new headline appears.
No crypto, no finance, no uninvited tracking.
"""
import hashlib
import re
import uuid
from datetime import datetime


# ── Blocked categories (never monitor regardless of what user says) ────────────

_BLOCKED = {
    # Brand / asset names — spelled the same in every language
    "bitcoin", "ethereum", "dogecoin", "solana", "binance",
    "nft", "blockchain", "defi", "altcoin", "memecoin", "coin", "token",
    # spellings of the "crypto" root across different languages
    "crypto", "kripto", "cripto", "krypto", "крипто", "仮想通貨", "暗号資産",
    "cryptocurrency",
}

def _is_blocked(topic: str) -> bool:
    t = topic.lower()
    return any(word in t for word in _BLOCKED)


# ── Slug / hash helpers ────────────────────────────────────────────────────────

def _slug(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", topic.lower().strip())[:40].strip("_")

def _title_hash(title: str) -> str:
    return hashlib.md5(title.encode("utf-8", errors="ignore")).hexdigest()[:12]


# ── Memory I/O ─────────────────────────────────────────────────────────────────

def _load() -> dict:
    from memory.memory_manager import _read_memory, _lock
    with _lock:
        data = _read_memory().get("monitors", {})
        if not isinstance(data, dict) or any(not isinstance(value, dict) for value in data.values()):
            raise ValueError("The topic monitor store is malformed; repair it before changing subscriptions")
        return data


def _mutate(update):
    """Keep monitor changes in the same atomic transaction as owner memories."""
    from memory.memory_manager import _write_memory, memory_transaction
    with memory_transaction() as memory:
        monitors = memory.setdefault("monitors", {})
        if not isinstance(monitors, dict) or any(not isinstance(value, dict) for value in monitors.values()):
            raise ValueError("The topic monitor store is malformed; repair it before changing subscriptions")
        result, changed = update(monitors)
        if changed:
            _write_memory(memory)
        return result


# ── Public API ─────────────────────────────────────────────────────────────────

def add_monitor(topic: str) -> str:
    topic = topic.strip()
    if not topic:
        return "Please specify a topic to monitor."
    if _is_blocked(topic):
        return "I don't monitor crypto or financial topics."
    def add(monitors):
        for data in monitors.values():
            if str(data.get("topic", "")).casefold() == topic.casefold():
                return f"Already monitoring: {data['topic']}", False
        slug = _slug(topic) or "topic"
        if slug in monitors:
            slug += "_" + hashlib.sha256(topic.casefold().encode("utf-8")).hexdigest()[:12]
        monitors[slug] = {
            "topic": topic, "id": uuid.uuid4().hex,
            "added": datetime.now().strftime("%Y-%m-%d"),
            "last_check": "", "last_hash": "",
        }
        return f"Now monitoring: {topic}", True
    return _mutate(add)


def remove_monitor(topic: str) -> str:
    topic = topic.strip().lower()
    if not topic:
        return "Please specify a topic to stop monitoring."
    def remove(monitors):
        exact = [key for key, val in monitors.items() if str(val.get("topic", "")).casefold() == topic.casefold()]
        matches = exact or [key for key, val in monitors.items() if topic in str(val.get("topic", "")).lower()]
        if len(matches) > 1:
            return "Several monitored topics match; use the full topic name: " + ", ".join(str(monitors[key].get("topic", key)) for key in matches), False
        if not matches:
            return f"Not found in monitored topics: {topic}", False
        label = monitors.pop(matches[0]).get("topic", topic)
        return f"Stopped monitoring: {label}", True
    return _mutate(remove)


def list_monitors() -> list[str]:
    return [v.get("topic", k) for k, v in _load().items()]


def check_all() -> list[str]:
    """
    Run all pending topic checks (once per day per topic).
    Returns a list of [MONITOR_ALERT] strings — empty if nothing new.
    """
    from actions.web_search import _ddg_news

    monitors = _load()
    if not monitors:
        return []

    today   = datetime.now().strftime("%Y-%m-%d")
    updates = {}

    for slug, data in monitors.items():
        if data.get("last_check") == today:
            continue                     # already checked today

        topic = data.get("topic", slug)
        try:
            results = _ddg_news(topic, max_results=5)
            if not results:
                # Empty/rate-limited responses are not a successful daily
                # check; let the next scheduled pass try again.
                continue

            top   = results[0]
            title = top.get("title", "").strip()
            if not title:
                continue

            h = _title_hash(title)
            update = {"last_check": today, "last_hash": h}

            snippet = top.get("snippet", "")[:150]
            source  = top.get("source", "")
            parts   = [f"[MONITOR_ALERT] {topic}", f"Headline: {title}"]
            if snippet:
                parts.append(snippet)
            if source:
                parts.append(f"Source: {source}")
            updates[slug] = (data, update, "\n".join(parts) if h != data.get("last_hash") else None)

        except Exception as e:
            print(f"[Monitor] ⚠️ Check failed for '{topic}': {e}")

    if not updates:
        return []
    def merge(current):
        alerts = []
        changed = False
        for slug, (original, update, alert) in updates.items():
            # A slow news lookup must not resurrect a removed subscription or
            # replace settings changed by another checker while it was running.
            if current.get(slug) != original:
                continue
            current[slug].update(update)
            changed = True
            if alert:
                alerts.append(alert)
        return alerts, changed
    return _mutate(merge)
