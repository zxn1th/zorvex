"""
The second way to hold the conversation: speech in, a model, speech out.

WHAT IT IS
    Gemini Live is one socket carrying audio in, audio out, transcripts and tool
    calls together, with the turn boundary decided by the server. This is the
    same conversation assembled from three separate pieces — an STT, an LLM and
    a TTS — behind an object that emits the events main.py already reads.

    Everything upstream of `receive()` is unchanged: the avatar, the lip-sync,
    the self-echo guard, push-to-talk, the wake word, undo, the confirmation
    gate, memory, and every action and plugin. They cannot tell which engine is
    running, and that is the whole design.

WHAT IT HONESTLY COSTS
    Live answers in roughly 0.3-0.6s because there is no separate recognition
    step, no separate synthesis step and no round trip to find the end of a
    turn. Here there are all three, in series. On ordinary hardware expect
    1.5-4s, and a turn that calls a tool costs TWO model round trips rather than
    one, because a stateless chat API has to be asked again with the result.

    So this is not a faster assistant. It is the assistant continuing to work
    when the quota is gone, the network is down, or the microphone is not
    allowed to leave the building.

THE DEADLOCK THIS FILE IS SHAPED AROUND
    main.py calls `send_tool_response()` from INSIDE its `async for` over
    `receive()` — see the tool_call branch of `_receive_audio`. If that call
    waited for the generation it triggers, it would be waiting for events that
    only the loop it is blocking can consume. The whole turn would stop, once,
    on the first tool call, and look exactly like a model that hung.

    So every send method here does the same thing: record what happened, kick
    off work as a task, return. Nothing that main.py awaits ever waits for the
    model.

LANGUAGE AT THE TTS BOUNDARY
    The system prompt and the model decide which language to answer in. The
    accepted input language and the reply text can guide pronunciation in a
    provider that supports a locale. Conversation messages stay as written.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from contextlib import AsyncExitStack
from typing import Any, AsyncIterator, Optional

from core import outcome
from core.voice_tools import MAX_ARGUMENT_CHARS, MAX_CALLS_PER_TURN, encode_tool_args
from . import schema
from .tool_menu import ToolMenu
from .base import DEFAULT_CAPS, FunctionCall, Msg, ToolCallCancellation

# How much conversation to carry. Gemini Live compresses its own context with a
# sliding window server-side; a stateless chat API has no such thing, so the
# window is kept here.
#
# Counted in characters rather than tokens on purpose: a real tokenizer would
# mean a dependency and a model-specific vocabulary, and the number it produces
# would still be an estimate for every model but one. Four characters per token
# is close enough for a budget whose only job is to stay well inside a context
# window.
_DEFAULT_HISTORY_CHARS = 24_000
# Bound the producer as well as the host's playback queue. A fast synthesizer
# must not build minutes of stale PCM ahead of the actual speaker.
_EVENT_QUEUE_SIZE = 32
_AUDIO_EVENT_BYTES = 960  # 20 ms, 24 kHz mono signed 16-bit PCM
# Read a little ahead while the previous sentence is being synthesized. This
# bounds text waiting for speech as well as the PCM queue above.
_SPEECH_LOOKAHEAD = 2
_DEFAULT_PHRASE_FLOOR = 28

# ── Finding the end of a turn ────────────────────────────────────────────────
# Gemini Live decides this on the server: it hears the user stop and closes the
# turn. Nothing here does that for us, so it is decided from the audio.
#
# Deliberately energy and silence, not a model. A neural voice-activity detector
# would be better at it and would also mean a second download, a second thing to
# warm up and a second thing that behaves differently per platform. Push-to-talk
# remains the exact answer for anybody who wants one; this is what makes the
# engine usable without it.
#
# The threshold is not a constant. A fixed one is wrong in both directions — it
# never triggers in a noisy room and never stops in a silent one — so the noise
# floor is measured continuously from the quietest recent frames and speech is
# whatever stands well above it.
_VAD_SILENCE_MS = 700      # quiet for this long after speech = the turn ended
_VAD_MIN_SPEECH_MS = 250   # shorter than this is a cough, a click, a door
_VAD_MAX_TURN_S = 30.0     # a runaway stream is flushed rather than kept for ever
_VAD_FLOOR_MARGIN = 3.5    # speech is this many times the measured noise floor
_VAD_ABSOLUTE_MIN = 0.006  # ...and never below this, so a silent room's own
                           # floor of near-zero cannot make hiss into speech
_ROLLING_PAUSE_MS = 120

# ── Stopping a model that will not stop ──────────────────────────────────────
# Gemini Live ends a turn itself. A chat API does not: every tool result is a
# fresh request, and if the model answers it with the same tool call again, the
# loop has no floor.
#
# It happened on the first real attempt. "open whatsapp" opened WhatsApp four
# times — the tool worked, returned "Opened WhatsApp", and a small model asked
# for it again rather than replying. Every repeat launched the application
# again, on top of the copy already running.
#
# Two limits, because they catch different faults. A REPEATED call is a model
# that did not understand the result it got, and re-running the tool is
# actively harmful — so it is answered from what the tool already returned and
# never reaches the app twice. A long chain of DIFFERENT calls is a model
# wandering, which is not harmful but is not converging either, so it is capped
# and told to answer with what it has.
_MAX_TOOL_ROUNDS = 4


class PipelineEngine:
    """STT -> LLM -> TTS, wearing the Live session's interface."""

    def __init__(self, llm, stt=None, tts=None, *, config=None,
                 log=None, history_chars: int = _DEFAULT_HISTORY_CHARS):
        self._llm = llm
        self._provider_session = AsyncExitStack()
        self._chat = None
        self._stt = stt
        self.acoustic_persona_context = None
        self._pending_phrase_floor = self._reply_phrase_floor = _DEFAULT_PHRASE_FLOOR
        self.spoken_text_normalization_enabled = False
        self.interruption_tolerance_enabled = False
        self._rolling = None
        if (getattr(stt, "partial_enabled", False)
                and (getattr(stt, "caps", {}) or {}).get("partial")
                and callable(getattr(stt, "transcribe_rolling", None))):
            from core.rolling_recognition import RollingRecognition
            self._rolling = RollingRecognition(stt)
        self._tts = tts
        self._fallback_tts = None
        self._voice_retry_at = 0.0
        self._reply_voice = None
        self._pending_language = self._reply_language = ""
        self._streaming_voice = None
        self._log = log or (lambda m: None)
        self._history_chars = history_chars

        self.caps = dict(DEFAULT_CAPS)
        llm_caps = getattr(llm, "caps", {}) or {}
        self.caps.update({
            "tools": bool(llm_caps.get("tools")),
            "tool_format": llm_caps.get("tool_format"),
            "max_tools": llm_caps.get("max_tools"),
            "max_tool_chars": llm_caps.get("max_tool_chars"),
            "vision": bool(llm_caps.get("vision")),
            "audio_out": tts is not None,
            # A local pipeline has no server deciding when the user has started
            # talking over it. Until an engine can do that, `interrupt()` stops
            # playback and this stays false rather than claiming otherwise.
            "barge_in": False,
            "non_blocking": False,
            "resumption": False,
        })

        # The system prompt and the tool declarations come from the config
        # main.py already built for the Live session — same prompt, same tools,
        # same identity, same memory. Nothing is composed twice.
        self._system = ""
        self._base_instruction = ""
        self._menu = None
        self._tools: Optional[list] = None
        self._declarations: list = []
        self._allowed_tools: frozenset[str] | None = None
        if config is not None:
            self._read_config(config)

        self._history: list[dict] = []
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=_EVENT_QUEUE_SIZE)
        self._gen: Optional[asyncio.Task] = None
        self._closed = False
        # Tool calls handed out and not yet answered. A model that emits two
        # calls in one turn must have BOTH answered before the next generation,
        # or the second result arrives with no call to attach to and several
        # servers reject the whole request for it.
        self._awaiting: dict[str, str] = {}
        self._tool_results: dict[str, dict] = {}
        self._duplicate_calls: dict[str, str] = {}
        self._tool_content: list[Any] = []
        self._pending_content: list[Any] = []
        self.topic_memory_instruction = None
        self._pending_recall_topic = self._reply_recall_topic = ""
        # What has already been run this turn: signature -> the result the tool
        # gave. Cleared when the user speaks again.
        self._done_calls: dict[tuple[str, str], str] = {}
        self._pending_sigs: dict[str, tuple[str, str]] = {}
        self._call_serial = 0
        self._rounds = 0
        self._final_attempt = False
        # Something arrived while a generation was running and still needs an
        # answer once that one is finished.
        self._followup = False
        self._mic: list[bytes] = []
        self._mic_bytes = 0
        self._mic_carry = b""
        # Capturing must never await a recognizer: the host gives each realtime
        # send only three seconds, while CPU recognition can legitimately take
        # longer. Snapshot completed utterances and recognize them in order.
        self._transcription_queue: asyncio.Queue = asyncio.Queue(maxsize=4)
        self._transcription_worker: Optional[asyncio.Task] = None
        self._transcription_lock = asyncio.Lock()
        self._recognition_tasks: set[asyncio.Task] = set()
        self._recognition_backlogged = False
        # Turn detection state. `auto_turn` is off unless something switches it
        # on, so push-to-talk keeps behaving exactly as it does today.
        self.auto_turn = False
        self._on_turn_end = None          # set by main.py: what to do on a flush
        self._vad_floor = _VAD_ABSOLUTE_MIN
        self._vad_speech_ms = 0.0
        self._vad_quiet_ms = 0.0
        self._vad_started = False
        self._vad_silence_ms = _VAD_SILENCE_MS
        self._vad_levels = None
        self._neural_vad = None
        # Per-turn stage timings, printed to the console when the turn ends.
        self._timing: dict = {}

    # ── configuration ────────────────────────────────────────────────────────
    def _read_config(self, config) -> None:
        si = getattr(config, "system_instruction", None)
        self._base_instruction = str(si or "")

        decls: list = []
        for group in (getattr(config, "tools", None) or []):
            fd = (group.get("function_declarations") if isinstance(group, dict)
                  else getattr(group, "function_declarations", None))
            if fd:
                decls.extend(fd)

        self._menu = ToolMenu(decls if self.caps.get("tools") else [],
                              self.caps.get("max_tools"), self.caps.get("max_tool_chars"))
        self._offer(self._menu.choose(""))
        if self._menu.limited:
            self._log(f"SYS: Selecting tools per request from {len(self._menu.catalog)} session tools.")

    def _offer(self, declarations) -> None:
        self._declarations = declarations
        self._allowed_tools = frozenset(self.tool_names())
        fmt = self.caps.get("tool_format")
        self._tools = (schema.convert(declarations, fmt)
                       if declarations and fmt != "prompt" else None)
        self._system = self._system_with_prompt_tools(self._base_instruction)

    def update_system_instruction(self, instruction: str) -> None:
        """Refresh per-turn persona context without rebuilding local providers."""
        self._base_instruction = instruction
        self._system = self._system_with_prompt_tools(instruction)

    def _system_with_prompt_tools(self, instruction: str) -> str:
        system = str(instruction or "").strip()
        if self._menu and self._menu.guidance:
            system += "\n\n[WORK PROCEDURE]\n" + self._menu.guidance.strip()
        if (self.caps.get("tools")
                and self.caps.get("tool_format") == "prompt"
                and self._declarations):
            system = (system + "\n\n" + schema.to_prompt(self._declarations)).strip()
        return system

    def tool_names(self) -> list[str]:
        """What the model was actually offered. main.py uses this to decide what
        the assistant should be told it cannot do."""
        out = []
        for d in self._declarations:
            n = d.get("name") if isinstance(d, dict) else getattr(d, "name", "")
            if n:
                out.append(n)
        return out

    def is_busy(self) -> bool:
        """Whether a user turn is being heard, answered or waiting on tools.

        The host uses this to defer unsolicited speech across the entire local
        turn, including gaps before the first transcript or synthesized audio.
        """
        if self._closed:
            return False
        return bool(
            self._awaiting
            or self._recognition_tasks
            or (self._rolling is not None and self._rolling.busy)
            or not self._transcription_queue.empty()
            or (self._transcription_worker is not None
                and not self._transcription_worker.done())
            or (self._gen is not None and not self._gen.done())
        )

    # ── history ──────────────────────────────────────────────────────────────
    def snapshot_history(self) -> list[dict[str, str]]:
        """Copy bounded conversational text for a host-controlled reconnect.

        Tool calls/results, images and system instructions never cross this
        boundary. Restoring context must not replay an action or carry stale
        capability/persona rules into a newly configured engine.
        """
        return self._plain_history(self._history)

    def restore_history(self, snapshot) -> None:
        """Restore text context on an idle engine without generating a reply."""
        if self._closed or self.is_busy():
            raise RuntimeError("Conversation history can only be restored to an idle open engine")
        if not isinstance(snapshot, (list, tuple)):
            raise ValueError("Conversation history must be a list of text messages")
        self._history = self._plain_history(snapshot)

    def _plain_history(self, history) -> list[dict[str, str]]:
        plain = []
        for entry in history:
            if not isinstance(entry, dict):
                continue
            role, content = entry.get("role"), entry.get("content")
            if (role not in ("user", "assistant")
                    or not isinstance(content, str) or not content.strip()
                    or entry.get("tool_calls") or entry.get("tool_call_id")):
                continue
            # Fresh dictionaries are a deep copy because these are the only
            # accepted fields and both values are immutable strings.
            plain.append({"role": role, "content": content})
        # An unfinished request must not look like a fresh instruction when
        # another provider/session receives the restored conversation. Retain
        # context only through the last actual plain assistant response.
        while plain and plain[-1]["role"] != "assistant":
            plain.pop()
        return self._trimmed(plain)

    def _messages(self, instruction: str | None = None) -> list[dict]:
        system = self._system_with_prompt_tools(instruction) if instruction else self._system
        msgs = [{"role": "system", "content": system}] if system else []
        return msgs + self._trimmed()

    def _compact_history(self) -> None:
        """Retain the same bounded window that is sent, not every past turn.

        Compact only between generations. Pending tool calls keep their exact
        history pairs until their results arrive, so no action can be replayed
        merely because its request aged out of a display budget.
        """
        if not self._awaiting:
            answered_through = max((index for index, entry in enumerate(self._history)
                                    if entry.get("role") == "assistant"
                                    and not entry.get("tool_calls")), default=-1)
            for entry in self._history[:answered_through]:
                content = entry.get("content")
                if (entry.get("role") != "user" or not isinstance(content, list)
                        or not any(isinstance(part, dict) and part.get("type") == "image_url"
                                   for part in content)):
                    continue
                # Once answered, keep the user's actual question and the
                # answer, not megabytes of stale base64 on every later turn.
                # A newer image waiting behind this reply is left untouched.
                text = [str(part.get("text", "")) for part in content
                        if isinstance(part, dict) and part.get("type") == "text"]
                text.append("[Earlier image omitted from local history; request a fresh capture to inspect it again.]")
                entry["content"] = "\n".join(text)
            self._history[:] = self._trimmed()

    @staticmethod
    def _history_cost(entry: dict) -> int:
        """Estimate text context without serializing/counting base64 as prose."""
        content = entry.get("content")
        if not isinstance(content, list):
            return len(json.dumps(entry, ensure_ascii=False))
        cost = len(json.dumps({key: value for key, value in entry.items()
                              if key != "content"}, ensure_ascii=False))
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                # Images are preprocessed as images by the provider, not read
                # as base64 text tokens. Charge a conservative image allowance
                # so an ordinary screenshot cannot erase its own user turn.
                cost += 1024
            else:
                cost += len(json.dumps(part, ensure_ascii=False))
        return cost

    def _trimmed(self, history=None) -> list[dict]:
        """The tail of the conversation that fits the budget.

        Trimmed from the front, and never through the middle of an exchange: a
        tool result whose call has been trimmed away is an orphan that several
        servers reject outright, and a model that keeps the result without the
        request reads it as something the user said.
        """
        history = self._history if history is None else history
        if not history:
            return []
        # The latest exchange is the actual request being answered. An
        # oversized file/tool result must be excerpted, never make that whole
        # request (and its assistant/tool ID pairs) disappear from context.
        starts = [0]
        answered = False
        for index, entry in enumerate(history):
            if entry.get("role") == "user" and answered:
                starts.append(index)
                answered = False
            elif entry.get("role") == "assistant" and not entry.get("tool_calls"):
                answered = True
        # A follow-up queued during tool execution belongs with that unfinished
        # exchange: "summarize that" still needs the tool evidence. Completed
        # older exchanges are retained whole, rather than keeping an answer
        # after discarding the request and constraints that explain it.
        current = starts[-1]
        latest = self._fit_exchange(history[current:])
        total = sum(self._history_cost(entry) for entry in latest)
        cut, end = current, current
        for start in reversed(starts[:-1]):
            cost = sum(self._history_cost(entry) for entry in history[start:end])
            if total + cost > self._history_chars:
                break
            total += cost
            cut, end = start, start
        return history[cut:current] + latest

    def _fit_exchange(self, entries: list[dict]) -> list[dict]:
        """Bound large text while keeping the current role/tool envelope."""
        total = sum(self._history_cost(entry) for entry in entries)
        if total <= self._history_chars:
            return entries
        fields = []
        for index, entry in enumerate(entries):
            content = entry.get("content")
            if isinstance(content, str) and content:
                fields.append((index, None, content))
            elif isinstance(content, list):
                for part_index, part in enumerate(content):
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        fields.append((index, part_index, part["text"]))
        # Fairly distribute space after metadata. Short questions remain whole;
        # one giant tool output cannot crowd the user's question out entirely.
        costs = [len(json.dumps(value, ensure_ascii=False)) for _, _, value in fields]
        fixed = total - sum(costs)
        remaining = max(0, self._history_chars - fixed)
        allowances = {}
        ordered = sorted(range(len(fields)), key=lambda index: costs[index])
        for position, index in enumerate(ordered):
            allowance = min(costs[index], remaining // (len(ordered) - position))
            allowances[index] = allowance
            remaining -= allowance
        out = [dict(entry) for entry in entries]
        for index, (entry_index, part_index, value) in enumerate(fields):
            if costs[index] <= allowances[index]:
                continue
            clipped = self._clip_context(value, allowances[index])
            if part_index is None:
                out[entry_index]["content"] = clipped
            else:
                content = list(out[entry_index]["content"])
                content[part_index] = {**content[part_index], "text": clipped}
                out[entry_index]["content"] = content
        return out

    @staticmethod
    def _clip_context(text: str, encoded_limit: int) -> str:
        marker = "\n[Output truncated in local context; request a narrower range if needed.]\n"
        if encoded_limit <= len(json.dumps(marker)):
            return marker[:max(0, encoded_limit - 4)]
        low, high = 0, len(text)
        best = marker
        while low <= high:
            keep = (low + high) // 2
            head = (keep * 2) // 3
            tail = keep - head
            candidate = text[:head] + marker + (text[-tail:] if tail else "")
            if len(json.dumps(candidate, ensure_ascii=False)) <= encoded_limit:
                best, low = candidate, keep + 1
            else:
                high = keep - 1
        return best

    # ── the four methods main.py calls ───────────────────────────────────────
    def interruption_transcriber(self):
        """Offer a warm local decoder without requiring rolling turns."""
        stt = self._stt
        if (not self.interruption_tolerance_enabled or self._recognition_tasks
                or (self._rolling is not None and self._rolling.busy)
                or not (getattr(stt, "caps", {}) or {}).get("partial")
                or getattr(stt, "model", None) is None):
            return None
        return getattr(stt, "transcribe_rolling", None)

    def configure_endpointing(self, *, adaptive: bool = False, neural: bool = False) -> None:
        """Set optional custom-pipeline endpointing before microphone capture."""
        if adaptive:
            from collections import deque
            from core.turn_taking import HISTORY_FRAMES
            self._vad_levels = deque(maxlen=HISTORY_FRAMES)
        else:
            self._vad_levels = None
        self._neural_vad = None
        if neural and self._stt is not None:
            from core.neural_vad import try_load
            self._neural_vad = try_load()

    def set_automatic_turns(self, automatic: bool) -> None:
        if automatic == self.auto_turn:
            return
        if self._vad_started:
            self._flush_microphone_background()
        self._mic.clear()
        self._mic_bytes = 0
        self._mic_carry = b""
        self._reset_vad()
        self.auto_turn = automatic

    async def send_realtime_input(self, *, audio=None, audio_stream_end: bool = False) -> None:
        """Microphone PCM. Buffered until the turn ends; recognised then.

        Nothing is sent anywhere while the user is still speaking. With no STT
        configured the bytes are dropped rather than accumulated, so text-only
        operation does not grow a buffer nobody will ever read.
        """
        if self._stt is None or self._closed:
            return
        if audio_stream_end:
            self._flush_microphone_background()
            self._mic_carry = b""
            self._reset_vad()
            return
        data = _pcm_of(audio)
        if not data:
            return
        if self._mic_carry:
            data = self._mic_carry + data
        aligned = len(data) - len(data) % 2
        self._mic_carry = data[aligned:]
        data = data[:aligned]
        if not data:
            return
        self._mic.append(data)
        self._mic_bytes += len(data)
        if self.auto_turn:
            await self._watch_for_turn_end(data)
        else:
            from . import audio as _a
            if self._mic_bytes >= _a.MIC_RATE * _a.SAMPLE_WIDTH * _VAD_MAX_TURN_S:
                self._flush_microphone_background()

    async def _watch_for_turn_end(self, frame: bytes) -> None:
        """Decide from the audio whether the user has finished speaking."""
        from . import audio as _a

        samples = _a.to_float32(frame)
        if samples.size == 0:
            return
        import numpy as np

        rms = float(np.sqrt(np.mean(samples * samples)))
        ms = samples.size / _a.MIC_RATE * 1000.0

        # Learn the room from quiet frames only. Including sustained speech in
        # the upward estimate eventually raises the threshold above that same
        # voice and cuts a sentence off even though the person never paused.
        previous_threshold = max(self._vad_floor * _VAD_FLOOR_MARGIN,
                                 _VAD_ABSOLUTE_MIN)
        if rms < self._vad_floor:
            self._vad_floor = rms
        elif rms < previous_threshold:
            self._vad_floor += (rms - self._vad_floor) * 0.002

        threshold = max(self._vad_floor * _VAD_FLOOR_MARGIN, _VAD_ABSOLUTE_MIN)

        # Continuous speech must obey the cap too; checking it only in the
        # quiet branch meant a noisy room could buffer audio indefinitely.
        max_bytes = int(_a.MIC_RATE * _VAD_MAX_TURN_S) * _a.SAMPLE_WIDTH
        if self._mic_bytes >= max_bytes:
            self._reset_vad()
            self._flush_microphone_background()
            return

        is_speech = rms >= threshold
        if self._neural_vad is not None:
            neural_speech = self._neural_vad.is_speech(frame)
            if neural_speech is not None:
                is_speech = neural_speech
        if is_speech:
            if self._vad_quiet_ms and self._rolling is not None:
                self._rolling.discard()
            if self._vad_levels is not None:
                if ms == 20.0:
                    self._vad_levels.append(rms)
                else:
                    self._vad_levels.clear()
            self._vad_speech_ms += ms
            self._vad_quiet_ms = 0.0
            if self._vad_speech_ms >= _VAD_MIN_SPEECH_MS:
                self._vad_started = True
            return

        if not self._vad_started:
            # Nothing said yet. Do not let a long quiet stretch accumulate into
            # a buffer that will be transcribed as silence — keep only enough to
            # carry the leading consonant of whatever comes next.
            keep = int(_a.MIC_RATE * 0.3) * _a.SAMPLE_WIDTH
            while self._mic_bytes > keep and len(self._mic) > 1:
                self._mic_bytes -= len(self._mic.pop(0))
            self._vad_speech_ms = 0.0
            if self._vad_levels is not None:
                self._vad_levels.clear()
            return

        if self._vad_quiet_ms == 0 and self._vad_levels:
            from core.turn_taking import silence_budget_ms
            self._vad_silence_ms = silence_budget_ms(
                self._vad_levels, self._vad_floor, _VAD_SILENCE_MS)
        self._vad_quiet_ms += ms
        budget = self._vad_silence_ms
        if self._rolling is not None:
            if self._vad_levels is not None and (partial := self._rolling.partial_text()):
                from core.turn_taking import word_silence_budget_ms
                budget = word_silence_budget_ms(partial, budget, _VAD_SILENCE_MS)
            if (_ROLLING_PAUSE_MS <= self._vad_quiet_ms < budget
                    and not self._recognition_tasks and self._transcription_queue.empty()):
                self._rolling.consider(self._mic, self._mic_bytes, budget - self._vad_quiet_ms)
        if self._vad_quiet_ms >= budget:
            self._reset_vad()
            self._flush_microphone_background()

    def _reset_vad(self) -> None:
        self._vad_speech_ms = 0.0
        self._vad_quiet_ms = 0.0
        self._vad_started = False
        self._vad_silence_ms = _VAD_SILENCE_MS
        if self._vad_levels is not None:
            self._vad_levels.clear()
        if self._neural_vad is not None:
            self._neural_vad.reset()

    async def send_client_content(self, *, turns, turn_complete: bool = True,
                                  tool_continuation: bool = False,
                                  _spoken_phrase_floor: int = _DEFAULT_PHRASE_FLOOR,
                                  _topic_recall: bool = False,
                                  _recognized_language: str | None = None) -> None:
        """A user turn: text, an image, or both. Starts a generation."""
        if self._closed:
            return
        parts = (turns or {}).get("parts") if isinstance(turns, dict) else None
        content = self._to_content(parts or [])
        if content in ("", []):
            return
        if tool_continuation:
            if self._awaiting:
                self._tool_content.append(content)
            return

        # NOT emitted as "what the user said" — see `heard_speech`.
        #
        # `send_client_content` is how main.py injects everything: a system
        # alert about GPU load, a captured screenshot, the morning briefing, a
        # proactive check-in. All of them are `role: user`, because that is the
        # only way to put text into a conversation.
        #
        # Emitting an input transcript for each of them put them in the activity
        # log as though the person had said them. A real one read:
        #
        #     You: heyyy open whatsapp [SYSTEM_ALERT] GPU load is at 96%. ...
        #
        # Gemini Live does not do that: its `input_transcription` reports what
        # the MICROPHONE heard and nothing else, so injected text never appears
        # there. The engine matches it — the transcript is emitted where speech
        # is actually recognised, in `flush_microphone`.
        # Providers require every outstanding call to have a result before a
        # new user message. Preserve arrival order until tools and generation
        # cleanup have both finished.
        self._pending_content.append(content)
        self._pending_phrase_floor = _spoken_phrase_floor
        self._pending_language = (_recognized_language if _recognized_language is not None else
                                  getattr(self._stt, "detected_language", "") or "")
        self._pending_recall_topic = (content[:400] if _topic_recall and isinstance(content, str)
                                      and self.topic_memory_instruction is not None else "")
        if not self._awaiting:
            self._queue_generation()

    async def send_tool_response(self, *, function_responses) -> None:
        """Tool results. Returns immediately — see the module docstring."""
        if self._closed:
            return
        accepted = False
        for fr in function_responses or []:
            call_id = str(getattr(fr, "id", "") or "")
            # A late or duplicate result must not create an orphan tool message
            # or start another generation after its turn has already ended.
            if call_id not in self._awaiting:
                continue
            name = self._awaiting[call_id]
            accepted = True
            payload = getattr(fr, "response", None)
            if isinstance(payload, dict) and "result" in payload:
                payload = payload["result"]
            received_name = getattr(fr, "name", None)
            if received_name and received_name != name:
                result = outcome.unverified(
                    name, "The receipt named a different tool. Check the current state before retrying.")
            elif payload is None or (isinstance(payload, str) and not payload.strip()):
                result = outcome.unverified(
                    name, "The tool returned no receipt. Check its state before retrying.")
            else:
                result = _stringify(payload)
            sig = self._pending_sigs.pop(call_id, None)
            if sig is not None:
                self._done_calls[sig] = result
            entry = self._tool_results.setdefault(call_id, {
                "role": "tool",
                "tool_call_id": call_id or name,
                "name": name,
            })
            entry["content"] = result
            self._awaiting.pop(call_id, None)

        # Only ask the model again once every call it made has an answer.
        if accepted and not self._awaiting:
            started = self._timing.pop("tool_at", None)
            if started is not None:
                self._tick("tools", time.monotonic() - started)
            self._append_tool_results()
            self._history.extend({"role": "user", "content": content}
                                 for content in self._tool_content)
            self._tool_content.clear()
            if self._rounds >= _MAX_TOOL_ROUNDS:
                self._final_attempt = True
            self._queue_generation()

    def _append_tool_results(self) -> None:
        for duplicate_id, source_id in self._duplicate_calls.items():
            self._tool_results[duplicate_id]["content"] = self._tool_results[source_id]["content"]
        self._history.extend(self._tool_results.values())
        self._tool_results.clear()
        self._duplicate_calls.clear()

    def _admit_pending_content(self) -> None:
        """Append queued requests only after the preceding reply/tool results."""
        if self._pending_content:
            if self._menu and self._menu.catalog:
                # Never rank on tool results, screenshots or recalled text.
                request = self._pending_content[-1]
                if isinstance(request, list):
                    request = " ".join(p.get("text", "") for p in request if p.get("type") == "text")
                self._offer(self._menu.choose(request if isinstance(request, str) else ""))
            self._history.extend({"role": "user", "content": content}
                                 for content in self._pending_content)
            self._pending_content.clear()
            self._reply_phrase_floor = self._pending_phrase_floor
            self._pending_phrase_floor = _DEFAULT_PHRASE_FLOOR
            self._reply_recall_topic, self._pending_recall_topic = self._pending_recall_topic, ""
            self._done_calls.clear()
            self._rounds = 0
            self._final_attempt = False
            self._reply_voice = None
            self._reply_language, self._pending_language = self._pending_language, ""

    async def receive(self) -> AsyncIterator[Msg]:
        while True:
            msg = await self._queue.get()
            if msg is None:
                return
            yield msg

    async def close(self) -> None:
        self._closed = True
        worker = self._transcription_worker
        recognition = set(self._recognition_tasks)
        if worker is not None:
            recognition.add(worker)
        recognition.discard(asyncio.current_task())
        for task in recognition:
            task.cancel()
        if recognition:
            await asyncio.gather(*recognition, return_exceptions=True)
        if self._rolling is not None:
            await self._rolling.close()
        while not self._transcription_queue.empty():
            self._transcription_queue.get_nowait()
            self._transcription_queue.task_done()
        if self._gen and not self._gen.done():
            self._gen.cancel()
            await asyncio.gather(self._gen, return_exceptions=True)
        await self._provider_session.aclose()
        for voice in (self._tts, self._fallback_tts):
            close_voice = getattr(voice, "aclose", None)
            if close_voice is not None:
                await close_voice()
        self._mic.clear()
        self._mic_bytes = 0
        self._mic_carry = b""
        self._awaiting.clear()
        self._pending_content.clear()
        self._pending_phrase_floor = self._reply_phrase_floor = _DEFAULT_PHRASE_FLOOR
        self._pending_language = self._reply_language = ""
        self._pending_recall_topic = self._reply_recall_topic = ""
        self._pending_sigs.clear()
        self._tool_results.clear()
        self._duplicate_calls.clear()
        self._tool_content.clear()
        # The host's receiver has normally been cancelled before close. A full
        # backpressured queue must not make session shutdown wait for a reader
        # that will never return, or retain its old audio after teardown.
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)

    async def warmup(self) -> None:
        """Get every part ready before the user speaks.

        Measured on the speech model: without this the FIRST thing anybody says
        is answered after 8.9 seconds and everything after it after 1.2. The
        eight seconds are a one-off cost of bringing the recogniser up, and the
        worst possible moment to spend them is the first sentence — a person who
        waits that long assumes it is broken and says it again, which produces
        two overlapping turns.
        """
        # Both ends, concurrently: the speech model and the voice each have a
        # one-off cost, and they do not need each other.
        jobs = []
        for part in (self._stt, self._tts):
            warm = getattr(part, "warmup", None)
            if warm is not None:
                jobs.append(warm(self._log))
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)

    # ── interruption ─────────────────────────────────────────────────────────
    def interrupt(self) -> None:
        """Stop the current generation. Called when the user talks over it.

        The generation is cancelled but the history is left as it is: whatever
        was already said was heard, and deleting it would make the assistant
        deny having said something the user is replying to.
        """
        if self._gen and not self._gen.done():
            self._gen.cancel()
        self._followup = False
        self._reply_voice = None
        self._pending_language = self._reply_language = ""
        # Calls may still be queued in receive(), or executing in the host.
        # Complete their history pairs locally and ignore late results, so the
        # next user turn never waits forever for a call we just discarded.
        cancelled_ids = list(self._awaiting)
        for call_id, name in self._awaiting.items():
            entry = self._tool_results.setdefault(call_id, {
                "role": "tool", "tool_call_id": call_id, "name": name})
            entry["content"] = "Interrupted before the result was received. Check the current state before retrying."
        self._append_tool_results()
        self._tool_content.clear()
        self._awaiting.clear()
        self._pending_sigs.clear()
        self._timing.pop("tool_at", None)
        self._history.extend({"role": "user", "content": content}
                             for content in self._pending_content)
        self._pending_content.clear()
        self._pending_phrase_floor = self._reply_phrase_floor = _DEFAULT_PHRASE_FLOOR
        # Remove stale output and terminate the cancelled turn explicitly so
        # main.py does not discard the next user's answer as interrupted audio.
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        if cancelled_ids:
            self._queue.put_nowait(Msg(tool_call_cancellation=ToolCallCancellation(cancelled_ids)))
        self._queue.put_nowait(Msg.turn_end())

    # ── generation ───────────────────────────────────────────────────────────
    def _queue_generation(self) -> None:
        """Answer this, after whatever is already being answered.

        The first version cancelled the generation in flight. That is right for
        a person talking over the assistant — and `interrupt()` is what does
        that — but `send_client_content` is ALSO how a background monitor drops
        a GPU alert into the conversation, and it fired while the assistant was
        halfway through answering something else. The answer in progress was
        cancelled and replaced by a reply about the graphics card.

        Nothing that arrives this way is urgent enough to destroy an answer the
        user is waiting for. It waits its turn.
        """
        if self._closed:
            return
        if self._gen and not self._gen.done():
            self._followup = True
            return
        self._followup = False
        self._admit_pending_content()
        self._launch_generation()

    def _launch_generation(self) -> None:
        task = asyncio.create_task(self._generate())
        self._gen = task
        task.add_done_callback(self._generation_finished)

    def _generation_finished(self, task: asyncio.Task) -> None:
        # A new utterance can arrive while cancellation is still unwinding.
        # Start it after cleanup, including the cancelled-generation path.
        if self._gen is not task:
            return
        self._compact_history()
        if self._followup and not self._awaiting:
            self._queue_generation()

    def _prepare_tool_calls(self, calls: list[FunctionCall], text: str) -> tuple[list[FunctionCall], bool]:
        """Keep wire call/result pairs in order and correlate host replies independently."""
        signed_batch = any(call.thought_signature for call in calls)
        wire_ids = set()
        entries, fresh = [], []
        pending = {}
        next_menu = None
        needs_correction = False
        for call in calls:
            error = call.argument_error
            if self._allowed_tools is not None and call.name not in self._allowed_tools:
                error = "Use a tool declared for the current session."
            signature = None
            arguments = "{}"
            if not error:
                try:
                    signature = _signature(call)
                    raw = call.wire_arguments
                except ValueError as exc:
                    error = str(exc)
                else:
                    if raw is not None and not isinstance(raw, str):
                        error = "Send a valid JSON object for the tool arguments."
                    elif raw and len(raw) > MAX_ARGUMENT_CHARS:
                        error = "The tool arguments exceed the 32,000-character limit."
                    else:
                        arguments = raw or signature[1]
            if not error and signature in pending and not signed_batch:
                continue
            self._call_serial += 1
            host_id = f"zorvex_{self._call_serial}"
            wire_id = call.id if signed_batch and call.id and call.id not in wire_ids else host_id
            while wire_id in wire_ids:
                wire_id += "_"
            wire_ids.add(wire_id)
            needs_correction |= bool(error)
            if (not error and signature not in self._done_calls and signature not in pending
                    and len(self._done_calls) + len(pending) >= MAX_CALLS_PER_TURN):
                error = "Tool limit reached. Summarize the results before issuing more calls."
            wire_call = {"id": wire_id, "type": "function", "function": {
                "name": call.name,
                "arguments": arguments,
            }}
            if call.thought_signature:
                wire_call["extra_content"] = {"google": {"thought_signature": call.thought_signature}}
            entries.append(wire_call)
            result = {"role": "tool", "tool_call_id": wire_id, "name": call.name}
            self._tool_results[host_id] = result
            if error:
                result["content"] = outcome.failed(call.name, error)
            elif self._menu and self._menu.can_search and call.name == "find_tools":
                # Search is the only local pseudo-call. Keep this generation's
                # allowlist fixed until every call in the batch has been checked.
                needs_correction = True
                try:
                    if next_menu is not None:
                        raise ValueError("Request one tool lookup at a time.")
                    next_menu = self._menu.search(call.args)
                    names = [schema._parts(d)[0] for d in next_menu]
                    result["content"] = "Nothing executed. Available next: " + ", ".join(names)
                except ValueError as exc:
                    result["content"] = outcome.failed(call.name, str(exc))
            elif signature in self._done_calls:
                result["content"] = self._done_calls[signature]
            elif signature in pending:
                self._duplicate_calls[host_id] = pending[signature]
            else:
                pending[signature] = host_id
                self._awaiting[host_id] = call.name
                self._pending_sigs[host_id] = signature
                fresh.append(FunctionCall(host_id, call.name, call.args))
        if next_menu is not None:
            self._offer(next_menu)
        self._history.append({"role": "assistant", "content": text or None, "tool_calls": entries})
        return fresh, needs_correction

    async def _generate(self) -> None:
        said: list[str] = []
        generated: list[str] = []
        phrase_floor, self._reply_phrase_floor = self._reply_phrase_floor, _DEFAULT_PHRASE_FLOOR
        topic, self._reply_recall_topic = self._reply_recall_topic, ""
        speaker = _SentenceSpeaker(self, said)
        calls: list[FunctionCall] = []
        t0 = time.monotonic()
        self._timing.setdefault("turn_started", t0)
        first_word = None
        thinking = _ReasoningFilter()
        pending = ""            # visible text not yet a whole sentence
        history_at = len(self._history)
        recorded = False
        stream = None
        try:
            if self._chat is None:
                open_streaming = getattr(self._llm, "open_streaming", None)
                self._chat = (await self._provider_session.enter_async_context(open_streaming())
                              if open_streaming else self._llm.chat)
            instruction = None
            if topic and self.topic_memory_instruction is not None:
                try:
                    instruction = await asyncio.to_thread(self.topic_memory_instruction, topic)
                except Exception:
                    pass  # Ordinary recall and the base instruction remain available.
            stream = self._chat(
                self._messages(instruction) + ([{"role": "user", "content":
                    "Answer briefly from the available tool results. Do not call more tools."}]
                    if self._final_attempt else []),
                None if self._final_attempt else self._tools)
            async for ev in stream:
                if ev.get("text"):
                    visible = thinking.feed(ev["text"])
                    if visible and first_word is None:
                        first_word = time.monotonic() - t0
                    pending += visible
                    defer_prompt = (self.caps.get("tool_format") == "prompt"
                                    and pending.lstrip().startswith(("{", "`")))
                    # Start speech at a natural opening phrase; keep remaining
                    # sentences together and keep prompt-tool JSON out of TTS.
                    ready, pending = (([], pending) if defer_prompt
                                      else _take_sentences(pending, first_phrase=not generated
                                                           and self._tts is not None,
                                                           normalize=self.spoken_text_normalization_enabled,
                                                           phrase_floor=phrase_floor))
                    for sentence in ready:
                        generated.append(sentence)
                        await speaker.put(sentence)
                if ev.get("tool_calls"):
                    calls.extend(ev["tool_calls"])

            pending += thinking.flush()
            tail = pending.strip()
            text = " ".join(generated + ([tail] if tail else []))
            if not calls and self.caps.get("tool_format") == "prompt":
                parsed = _parse_prompt_call(text, set(self.tool_names()))
                if parsed:
                    calls, text, tail = [parsed], " ".join(generated), ""
            if tail:
                if first_word is None:
                    first_word = time.monotonic() - t0
                await speaker.put(tail)
            model_elapsed = time.monotonic() - t0
            # Preserve the event contract: acknowledgement audio precedes the
            # tool event, and all speech precedes turn-complete. The model has
            # meanwhile been able to generate ahead of slow sentence synthesis.
            await speaker.finish()
            if thinking.hid:
                self._timing["thought"] = thinking.hid

            if calls:
                # Give a model one final chance to answer without tools. A
                # provider can ignore that instruction, so also enforce the
                # limit locally instead of regenerating forever.
                if self._final_attempt:
                    line = "I stopped because the model kept requesting tools. Please refine the request."
                    self._history.append({"role": "assistant", "content": line})
                    await self._emit(Msg.said(line))
                    await self._speak(line, language=speaker.language)
                    await self._emit(Msg.turn_end())
                    return
                self._rounds += 1
                fresh, needs_correction = self._prepare_tool_calls(calls, text)
                recorded = True
                if not fresh:
                    self._append_tool_results()
                    self._final_attempt = self._rounds >= _MAX_TOOL_ROUNDS or not needs_correction
                    self._queue_generation()
                    return

                self._tick("llm", model_elapsed, first_word, text)
                self._timing["tool_at"] = time.monotonic()
                self._timing["tool_names"] = ", ".join(sorted({call.name for call in fresh}))
                await self._emit(Msg.calls(fresh))
                # No turn_end here: the turn continues once the results arrive.
                # Emitting one would make main.py log a half-finished answer as
                # if it were the whole reply.
                return

            self._tick("llm", model_elapsed, first_word, text)
            if text:
                self._history.append({"role": "assistant", "content": text})
                recorded = True

            self._log(f"SYS: replied in {time.monotonic() - t0:.1f}s")
            self._print_timing()
            await self._emit(Msg.turn_end())
        except asyncio.CancelledError:
            await speaker.cancel()
            if said and not recorded:
                self._history.insert(history_at, {
                    "role": "assistant", "content": " ".join(said)})
            raise
        except Exception as e:
            await speaker.cancel()
            # A failed generation must still end the turn. Without this the UI
            # sits in THINKING for ever and the stall watchdog reconnects an
            # engine whose only problem was one bad request.
            self._report("the language model", self._llm, e)
            line = _failure_line("the language model", e)
            if said and not recorded:
                self._history.insert(history_at, {
                    "role": "assistant", "content": " ".join(said)})
            self._history.append({"role": "assistant", "content": line})
            await self._emit(Msg.said(line))
            await self._speak(line, language=speaker.language)
            await self._emit(Msg.turn_end())
        finally:
            await speaker.cancel()
            # Cancellation can land in the bounded speech queue rather than
            # inside the model iterator. Join its cleanup explicitly so an
            # abandoned HTTP/model stream does not survive session shutdown.
            close_stream = getattr(stream, "aclose", None)
            if close_stream is not None:
                try:
                    await close_stream()
                except Exception:
                    self._log("SYS: Model stream cleanup failed.")

    async def _speak(self, text: str, *, language: str | None = None) -> None:
        if self._tts is None:
            return
        from core.persona import format_spoken_sanitizer
        from core.spoken_text import spoken_language

        if language is None:
            language = getattr(self._stt, "detected_language", "")
        language = spoken_language(text, language)
        normalize = self.spoken_text_normalization_enabled
        text = format_spoken_sanitizer(_speakable(text, normalize=normalize),
                                       normalize=normalize, language=language or "")
        if not text.strip():
            return
        from . import audio as _a

        t0 = time.monotonic()
        first = None
        total = 0
        provider = self._reply_voice
        if provider is None:
            provider = (self._fallback_tts
                        if self._fallback_tts is not None and time.monotonic() < self._voice_retry_at
                        else self._tts)
        async def publish(voice):
            pending = b""
            speak = voice.speak
            if voice is self._tts:
                open_streaming = getattr(voice, "open_streaming", None)
                if open_streaming is not None:
                    if self._streaming_voice is None:
                        self._streaming_voice = await self._provider_session.enter_async_context(
                            open_streaming())
                    speak = self._streaming_voice
            voice_kwargs = {"language": language} if language and _accepts_language(speak) else {}
            stream = speak(text, **voice_kwargs)

            async def send_pcm(data):
                nonlocal first, total
                if not data:
                    return
                if first is None:
                    first = time.monotonic() - t0
                    self._reply_voice = voice
                total += len(data)
                await self._emit(Msg.audio(data))

            try:
                async for pcm in stream:
                    if not isinstance(pcm, (bytes, bytearray, memoryview)):
                        raise RuntimeError("the voice returned a non-PCM chunk")
                    data = pending + bytes(pcm)
                    packet_end = len(data) - len(data) % _AUDIO_EVENT_BYTES
                    pending = data[packet_end:]
                    # A queue slot should hold 20 ms of audio even when the
                    # provider splits packets into very small pieces.
                    await send_pcm(data[:packet_end])
            except Exception:
                aligned = len(pending) - len(pending) % _a.SAMPLE_WIDTH
                await send_pcm(pending[:aligned])
                raise
            finally:
                close_stream = getattr(stream, "aclose", None)
                if close_stream is not None:
                    try:
                        await close_stream()
                    except Exception:
                        self._log("SYS: Voice stream cleanup failed.")
            aligned = len(pending) - len(pending) % _a.SAMPLE_WIDTH
            await send_pcm(pending[:aligned])
            if aligned != len(pending):
                raise RuntimeError("the voice returned an incomplete PCM sample")

        try:
            await publish(provider)
            if total == 0:
                raise RuntimeError("the selected voice produced no audio")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Speech failing is NOT the model failing, and saying so was wrong
            # in a way that cost real time: with a broken voice the assistant
            # reported "I could not reach the model", which sent the search to
            # the language model — the one part that was working.
            self._report("the voice", provider, e)
            # Retry the sentence only before it has emitted audio.
            if total:
                return
            from .tts_system import SystemTTS
            if (provider is self._fallback_tts
                    or isinstance(provider, SystemTTS) and not provider.voice):
                return
            if self._fallback_tts is None:
                self._fallback_tts = SystemTTS({})
            self._voice_retry_at = time.monotonic() + 30.0
            # Retain a single speaker through tool results and cooldown expiry.
            # If the selected voice fails after earlier audio, let the next
            # reply use the fallback while this reply continues in text.
            if self._reply_voice is not None:
                return
            self._log("SYS: Using the system voice because the selected voice failed.")
            try:
                await publish(self._fallback_tts)
            except asyncio.CancelledError:
                raise
            except Exception as fallback_error:
                self._report("the system voice", self._fallback_tts, fallback_error)
                return

        # Accumulated rather than assigned: a turn that calls a tool speaks
        # twice, and the report should show what the voice cost for the whole
        # turn rather than for whichever half finished last.
        t = self._timing
        t["tts"] = t.get("tts", 0.0) + (time.monotonic() - t0)
        if t.get("tts_first") is None:
            t["tts_first"] = first
        # Seconds of sound produced, from the byte count: 16-bit mono at the
        # speaker's rate. Worth printing next to the time it took, because
        # "1.5s to make 2.1s of speech" and "1.5s to make 0.2s" are opposite
        # situations that a duration on its own cannot tell apart.
        t["spoke_s"] = t.get("spoke_s", 0.0) + (
            total / float(_a.SPEAKER_RATE * _a.SAMPLE_WIDTH))

    # ── where the seconds went ───────────────────────────────────────────────
    # A local pipeline is three services in series, and when a turn takes
    # nineteen seconds the only useful question is which of them took them. From
    # the outside all three look identical: silence.
    #
    # Printed to the console, never to the activity log — it is diagnostic
    # output, and the log is something the user reads. Set MARK_NO_TIMING=1 to
    # silence it.
    def _tick(self, key: str, value, first=None, text: str = "") -> None:
        t = self._timing
        t[key] = t.get(key, 0.0) + float(value or 0.0)
        if first is not None and t.get(f"{key}_first") is None:
            t[f"{key}_first"] = first
        if text:
            t["chars"] = t.get("chars", 0) + len(text)

    def _print_timing(self) -> None:
        import os

        if os.environ.get("MARK_NO_TIMING"):
            self._timing = {}
            return
        t, self._timing = self._timing, {}
        if not t:
            return

        def row(label: str, secs, detail: str) -> str:
            bar = "#" * min(30, int((secs or 0) * 2))
            return f"[Pipeline]   {label:<7}{(secs or 0):>7.2f}s  {bar:<30}  {detail}"

        lines = ["[Pipeline] -- turn " + "-" * 52]
        total = 0.0
        if "stt" in t:
            total += t["stt"]
            lines.append(row("hear", t["stt"],
                             f"{t.get('heard_s', 0):.1f}s of speech"
                             f"  |  {_name_of(self._stt)}"))
        if "llm" in t:
            total += t["llm"]
            first = t.get("llm_first")
            detail = (f"first word {first:.2f}s  |  " if first else "")
            hidden = t.get("thought", 0)
            lines.append(row("think", t["llm"],
                             f"{detail}{t.get('chars', 0)} chars"
                             + (f"  |  {hidden} thought (hidden)" if hidden else "")
                             + f"  |  {_name_of(self._llm)}"))
        if "tools" in t:
            total += t["tools"]
            lines.append(row("tools", t["tools"], t.get("tool_names", "")))
        if "tts" in t:
            total += t["tts"]
            first = t.get("tts_first")
            detail = (f"first sound {first:.2f}s  |  " if first else "")
            lines.append(row("speak", t["tts"],
                             f"{detail}{t.get('spoke_s', 0):.1f}s of audio"
                             f"  |  {_name_of(self._tts)}"))
        lines.append("[Pipeline]   " + "-" * 68)
        # Model streaming and synthesis overlap, so summing stage wall times
        # double-counts that work. Report the actual elapsed turn time instead.
        if "turn_started" in t:
            total = max(0.0, time.monotonic() - t["turn_started"])
        lines.append(f"[Pipeline]   {'total':<7}{total:>7.2f}s")
        _console("\n".join(lines))

    # ── saying what actually broke ───────────────────────────────────────────
    def _report(self, what: str, provider, exc: Exception) -> None:
        """Name the part, name the address, and put the traceback on the console.

        Two faults are being fixed here at once, both found by trying to debug a
        real failure from the activity log alone:

        THE LOG DID NOT SAY WHICH PART. Three services can fail in a local
        pipeline — recognition, the model, the voice — and every one of them
        produced the same "ConnectError: All connection attempts failed". That
        sentence names no host, so it cannot be acted on: it is equally
        consistent with Ollama being down and with ElevenLabs being unreachable.

        THE CONSOLE SAID NOTHING AT ALL. Everything here went to the activity
        log and nowhere else, so the terminal — where a person debugging this
        actually looks, and where main.py prints every other failure with a
        traceback — stayed empty.
        """
        import traceback

        where = _target_of(provider)
        detail = " ".join(str(exc).split())[:160] or exc.__class__.__name__
        self._log(f"SYS: {what} failed{f' ({where})' if where else ''} - "
                  f"{type(exc).__name__}: {detail}")
        _console(f"[Pipeline] {what} failed"
                 f"{f' at {where}' if where else ''}: "
                 f"{type(exc).__name__}: {detail}")
        traceback.print_exception(type(exc), exc, exc.__traceback__)

    async def _emit(self, msg: Msg) -> None:
        if self._closed:
            return
        if msg.data:
            # Providers may emit an entire sentence in one allocation. Slice
            # it into playback-size packets before entering the bounded queue;
            # backpressure preserves every syllable without retaining every
            # synthesized sentence until the receiver catches up.
            for offset in range(0, len(msg.data), _AUDIO_EVENT_BYTES):
                if self._closed:
                    return
                await self._queue.put(Msg.audio(msg.data[offset:offset + _AUDIO_EVENT_BYTES]))
            return
        await self._queue.put(msg)

    # ── conversion ───────────────────────────────────────────────────────────
    def _to_content(self, parts: list) -> Any:
        from .llm_openai import parts_to_openai
        content = parts_to_openai(parts)
        if isinstance(content, list) and not self.caps.get("vision"):
            # The model cannot see. Keep the words rather than sending an image
            # the endpoint will reject, and say what was dropped — silently
            # losing a screenshot makes the assistant look like it ignored the
            # question.
            kept = [p["text"] for p in content if p.get("type") == "text"]
            dropped = len(content) - len(kept)
            if dropped:
                kept.append(f"[an image was attached; this model cannot see "
                            f"images, so it was not included]")
            return "\n".join(kept)
        return content

    # ── speech recognition, at the end of a turn ─────────────────────────────
    def _take_microphone(self) -> bytes:
        pcm, self._mic, self._mic_bytes = b"".join(self._mic), [], 0
        return pcm

    def _flush_microphone_background(self) -> None:
        """Detach an automatic turn without blocking subsequent mic frames."""
        if self._closed or not self._mic:
            return
        pcm = self._take_microphone()
        preview = self._rolling.take(pcm) if self._rolling is not None else None
        try:
            self._transcription_queue.put_nowait((pcm, preview) if preview is not None else pcm)
        except asyncio.QueueFull:
            # A stalled recognizer must not grow private PCM without limit.
            # Keep the queued turns intact and explain the overload once.
            if not self._recognition_backlogged:
                self._log("SYS: Speech recognition is backed up; this utterance "
                          "was skipped. Wait a moment or use text.")
                self._recognition_backlogged = True
            return
        if self._transcription_worker is None or self._transcription_worker.done():
            self._transcription_worker = asyncio.create_task(self._drain_transcriptions())

    async def _drain_transcriptions(self) -> None:
        while not self._closed:
            try:
                item = self._transcription_queue.get_nowait()
            except asyncio.QueueEmpty:
                self._recognition_backlogged = False
                return
            try:
                if isinstance(item, tuple):
                    pcm, preview = item
                    await self._transcribe_microphone(pcm, 16000, preview)
                else:
                    await self._transcribe_microphone(item, 16000)
            finally:
                self._transcription_queue.task_done()

    async def flush_microphone(self, sample_rate: int = 16000) -> str:
        """Recognise what has been buffered and start a turn with it.

        Called by whatever decides a turn has ended — push-to-talk releasing,
        or voice activity detection. Kept separate from `send_realtime_input`
        because those two decisions belong to different parts of the app, and
        the engine should not be the thing guessing when someone stopped
        talking.
        """
        if self._closed or self._stt is None:
            return ""
        # Explicit push-to-talk release preserves capture order if an automatic
        # turn was already waiting for recognition.
        pcm = self._take_microphone()
        if self._rolling is not None:
            self._rolling.discard()
        self._mic_carry = b""
        self._reset_vad()
        if not pcm:
            return ""
        await self._transcription_queue.join()
        return await self._transcribe_microphone(pcm, sample_rate)

    async def _transcribe_microphone(self, pcm: bytes, sample_rate: int,
                                    preview: asyncio.Task | None = None) -> str:
        task = asyncio.current_task()
        self._recognition_tasks.add(task)
        try:
            async with self._transcription_lock:
                if self._closed:
                    return ""
                return await self._recognize_microphone(pcm, sample_rate, preview)
        finally:
            self._recognition_tasks.discard(task)

    async def _recognize_microphone(self, pcm: bytes, sample_rate: int,
                                    preview: asyncio.Task | None = None) -> str:
        from . import audio as _a

        t0 = time.monotonic()
        self._timing = {"heard_s": _a.duration_s(pcm, sample_rate), "turn_started": t0}
        try:
            text = await self._rolling.result(preview) if preview is not None else None
            if not text:
                text = (await self._stt.transcribe(pcm, sample_rate)).strip()
        except Exception as e:
            self._report("speech recognition", self._stt, e)
            return ""
        self._timing["stt"] = time.monotonic() - t0
        if text and not self._closed:
            preview_language = getattr(text, "language", "")
            language = preview_language or getattr(self._stt, "detected_language", "") or ""
            # THIS is what the user said, and the only thing that should reach
            # the activity log as "You:". Emitted here rather than in
            # `send_client_content`, which is also how the app injects system
            # alerts and screenshots — see the comment there.
            #
            # It also clears main.py's stall watchdog immediately, so a local
            # model taking its time never looks like a dead connection.
            await self._emit(Msg.heard(text))
            turn = {"role": "user", "parts": [{"text": text}]}
            phrase_floor = (await asyncio.to_thread(self._acoustic_phrase_floor, pcm, sample_rate)
                            if self.acoustic_persona_context is not None else _DEFAULT_PHRASE_FLOOR)
            options = {"_topic_recall": True} if self.topic_memory_instruction is not None else {}
            if phrase_floor != _DEFAULT_PHRASE_FLOOR:
                options["_spoken_phrase_floor"] = phrase_floor
            if language:
                options["_recognized_language"] = language
            await self.send_client_content(turns=turn, **options)
        return text

    def _acoustic_phrase_floor(self, pcm, sample_rate) -> int:
        try:
            context = self.acoustic_persona_context()
            if context is not None and context.is_owner_zenith and context.authenticated:
                from dataclasses import replace
                from core.affect import estimate_affect
                from core.persona import spoken_phrase_floor
                hint = estimate_affect(pcm, sample_rate)
                return spoken_phrase_floor(replace(context, acoustic_hint=hint))
        except Exception:
            pass
        return _DEFAULT_PHRASE_FLOOR


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────
class _SentenceSpeaker:
    """Bounded per-generation speech delivery, owned and cancelled by its turn.

    Only one sentence is synthesized at once, preserving output order and
    avoiding overlapping calls into a local voice model. A small text lookahead
    lets the language model keep streaming while that synthesis is in flight.
    """

    def __init__(self, engine: PipelineEngine, said: list[str]):
        self.engine = engine
        self.said = said
        self.language = engine._reply_language
        self.queue = asyncio.Queue(maxsize=_SPEECH_LOOKAHEAD)
        self.worker = None
        self.batch_sentences = bool(getattr(engine._tts, "batch_sentences", False))

    async def _deliver(self, sentences) -> None:
        for sentence in sentences:
            await self.engine._emit(Msg.said(sentence))
            self.said.append(sentence)
        await self.engine._speak(" ".join(sentences), language=self.language)

    async def _run(self) -> None:
        while True:
            sentence = await self.queue.get()
            if sentence is None:
                return
            batch = [sentence]
            finished = False
            if self.batch_sentences:
                # Keep startup immediate. Combine only sentences the model
                # has already produced so each one doesn't restart the voice.
                while len(batch) <= _SPEECH_LOOKAHEAD and not self.queue.empty():
                    next_sentence = self.queue.get_nowait()
                    if next_sentence is None:
                        finished = True
                        break
                    batch.append(next_sentence)
            await self._deliver(batch)
            if finished:
                return

    async def _put(self, sentence) -> None:
        if self.worker.done():
            await self.worker  # propagate a failed consumer before queueing
        try:
            self.queue.put_nowait(sentence)
        except asyncio.QueueFull:
            pending = asyncio.create_task(self.queue.put(sentence))
            try:
                await asyncio.wait((pending, self.worker),
                                   return_when=asyncio.FIRST_COMPLETED)
                if self.worker.done():
                    await self.worker
                await pending
            finally:
                if not pending.done():
                    pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    async def put(self, sentence: str) -> None:
        if self.engine._tts is None:
            await self._deliver((sentence,))
            return
        if self.worker is None:
            self.worker = asyncio.create_task(self._run(), name="pipeline-sentence-speech")
        await self._put(sentence)
        # Start the first sentence promptly even when the provider has a burst
        # of already buffered tokens ready without yielding the event loop.
        await asyncio.sleep(0)

    async def finish(self) -> None:
        if self.worker is not None:
            await self._put(None)
            await self.worker

    async def cancel(self) -> None:
        if self.worker is not None:
            if not self.worker.done():
                self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)


class _ReasoningFilter:
    """Removes a reasoning model's private thinking from what gets said.

    WHY THIS IS NOT OPTIONAL FOR LOCAL MODELS
        The models people actually run at home — qwen3, deepseek-r1, and every
        distill of them — think out loud before answering, inside
        `<think>...</think>`. Several servers pass that straight through as
        ordinary content.

        Without this the assistant reads its own reasoning aloud: half a minute
        of "the user is greeting me, I should respond warmly, let me consider..."
        spoken in full, before the greeting. It also lands in the activity log,
        the session summary and the avatar's mouth, and it is stored in the
        conversation history where it costs context on every later turn.

    WHY IT IS A FILTER AND NOT A REGEX
        The text arrives in stream chunks, and a tag is regularly split across
        two of them — "<thi" then "nk>". A pattern applied per chunk sees
        neither. So the tail of each chunk is held back until it is long enough
        to be sure it is not the beginning of a tag.
    """

    _OPEN = ("<think>", "<thinking>", "<reasoning>")
    _CLOSE = ("</think>", "</thinking>", "</reasoning>")
    _HOLD = max(len(t) for t in _OPEN + _CLOSE)

    def __init__(self) -> None:
        self._buf = ""
        self._inside = False
        self.hid = 0            # characters removed, for the timing report

    def feed(self, chunk: str) -> str:
        """Whatever of `chunk` is safe to say out loud."""
        self._buf += chunk
        out = []
        while True:
            if self._inside:
                idx, tag = _first_of(self._buf, self._CLOSE)
                if idx < 0:
                    break
                self.hid += idx + len(tag)
                self._buf = self._buf[idx + len(tag):]
                self._inside = False
                continue
            idx, tag = _first_of(self._buf, self._OPEN)
            if idx < 0:
                break
            out.append(self._buf[:idx])
            self._buf = self._buf[idx + len(tag):]
            self._inside = True

        # Ordinary prose can go straight to speech. Only a trailing prefix
        # such as "<thi" or "</reas" needs another delta to determine its role.
        start = self._buf.rfind("<", max(0, len(self._buf) - self._HOLD + 1))
        tags = self._CLOSE if self._inside else self._OPEN
        partial = self._buf[start:] if start >= 0 else ""
        if not partial or not any(tag.startswith(partial) for tag in tags):
            start = len(self._buf)
        body, self._buf = self._buf[:start], self._buf[start:]
        if self._inside:
            self.hid += len(body)
        else:
            out.append(body)
        return "".join(out)

    def flush(self) -> str:
        """The tail, once the stream has ended."""
        if self._inside:
            # An unterminated block. Dropping it is right: it is reasoning that
            # never reached a conclusion, and saying it is worse than silence.
            self.hid += len(self._buf)
            self._buf = ""
            return ""
        tail, self._buf = self._buf, ""
        return tail


def _first_of(text: str, tags) -> tuple:
    """The earliest of several tags in `text`, as (index, tag)."""
    best, found = -1, ""
    for tag in tags:
        i = text.find(tag)
        if i >= 0 and (best < 0 or i < best):
            best, found = i, tag
    return best, found


# The same two rules the voice uses to split — a space is required after `.!?`
# so version numbers survive, and not after the CJK, Arabic and Devanagari
# stops, which are not written with one.
_SENTENCE_END = re.compile(r"(?<!रु\.)(?<=[.!?…])\s+|(?<=[。！？؟۔।])\s*")
_NORMALIZED_SENTENCE_END = re.compile(r"(?<!\b[Rr][Ss]\.)" + _SENTENCE_END.pattern)
_CLAUSE_END = re.compile(r"(?<=[,;:،，；：—])\s+")


# Characters that belong in writing but not in speech.
#
# A model ends a friendly sentence with an emoji, and espeak — which is what
# Piper and every system voice phonemise with — has a NAME for each one. So
# "How can I help? 😊" is read out as "How can I help? smiling face with
# smiling eyes", which is both absurd and, at three seconds, longer than the
# sentence it decorates.
#
# Removed on the way to the voice ONLY. The emoji stays in the activity log and
# in the conversation history, because the model did write it and the person
# reading the log should see what was written.
#
# Ranges, not a list: a list of emoji is out of date the year it is written, and
# this has to work for whatever the model reaches for.
# EVERY RANGE HERE IS NARROW ON PURPOSE, AND THAT IS THE WHOLE LESSON.
#
# The first version ended with the range U+24C2-U+1F251, which is what most
# "strip emoji" snippets use. It spans a hundred and twenty thousand code
# points - including all of CJK. Tested with one Japanese sentence, it removed
# the sentence:
#
#     '日本語も大丈夫です。'  ->  ''
#
# An assistant that falls silent in Japanese, Chinese and Korean, in the name of
# not reading an emoji aloud. Nothing but a multilingual test would have caught
# it, and a range copied without checking is exactly how a project written in
# one language quietly breaks in every other.
_UNSPEAKABLE = re.compile(
    "["
    "🀀-🫿"     # emoji, pictographs, flags, skin tones
    "☀-➿"     # misc symbols and dingbats
    "←-⇿"     # arrows
    "⬀-⯿"     # shapes and more arrows
    "︀-️"     # variation selectors
    "‍"                 # zero-width joiner, which welds them together
    "™ℹ⁉‼"   # tm, info, !?, !!
    "]+", flags=re.UNICODE)


def _signature(call) -> tuple[str, str]:
    """What makes two tool calls the same request.

    Name plus arguments, with the arguments sorted so key order cannot make an
    identical call look new. The call id is deliberately NOT part of it — the
    model issues a fresh id every time it repeats itself, which is exactly the
    case this exists to catch."""
    return call.name, encode_tool_args(call.args)


def _speakable(text: str, *, normalize: bool = False) -> str:
    """What is left of a reply once the parts a voice cannot say are gone."""
    text = text or ""
    if normalize:
        text = text.replace("↔", " <-> ").replace("→", " -> ").replace("←", " <- ")
    cleaned = _UNSPEAKABLE.sub(" ", text)
    # Collapse the gaps the removal leaves, without touching line structure.
    return re.sub(r"[ 	]{2,}", " ", cleaned).strip()


def _take_sentences(buf: str, *, first_phrase: bool = False, normalize: bool = False,
                    phrase_floor: int = _DEFAULT_PHRASE_FLOOR) -> tuple:
    """Return speech-ready text and the unconsumed tail.

    The opening may use a clause boundary. Long unpunctuated text splits
    between words so synthesis can begin while the model is still writing.
    """
    out = []
    sentence_end = _NORMALIZED_SENTENCE_END if normalize else _SENTENCE_END
    while True:
        m = sentence_end.search(buf)
        if not m:
            break
        piece = buf[:m.end()].strip()
        if piece:
            out.append(piece)
        buf = buf[m.end():]
    if first_phrase and not out:
        # Keep tiny interjections with what follows. Requiring whitespace
        # also preserves times, formatted numbers and URLs.
        boundary = _CLAUSE_END.search(buf, phrase_floor)
        if boundary:
            return [buf[:boundary.end()].strip()], buf[boundary.end():]
    limit = 120 if first_phrase and not out else 320
    if len(buf) > limit:
        cut = buf.rfind(" ", 0, limit)
        if cut > 0:
            out.append(buf[:cut].strip())
            buf = buf[cut:].lstrip()
    return out, buf


def _accepts_language(voice) -> bool:
    """Whether this voice can be told what language to speak.

    Inspect the actual speech method, including a session wrapper or fallback.
    Providers that detect the language from text receive the ordinary call."""
    import inspect
    try:
        speak = getattr(voice, "speak", voice)
        return "language" in inspect.signature(speak).parameters
    except Exception:
        return False


def _console(text: str) -> None:
    """Print, on a console that may not be able to spell.

    THIS PROJECT HAS ALREADY BEEN KILLED BY THIS ONCE. A status line carrying an
    emoji raised UnicodeEncodeError on a non-UTF-8 console - cp1254 on a Turkish
    Windows, cp1251 on a Russian one, cp932 on a Japanese one - and because the
    print sat outside the tool's own try/except it escaped into the receive loop
    and took the session down. Mark LV fixed that occurrence.

    The first version of the timing report brought it straight back, with
    box-drawing characters, and made it worse: this print sits INSIDE
    `_generate`'s try, so the failure was caught and reported as "the language
    model failed". A diagnostic that blames the wrong component is worse than no
    diagnostic, and it was the tests that noticed rather than a user.

    So the report is ASCII, and this is the second line of defence - an
    exception's own text can contain any character at all.
    """
    try:
        print(text)
    except Exception:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            print(text.encode(enc, "replace").decode(enc, "replace"))
        except Exception:
            pass                # a message is never worth an exception


def _name_of(provider) -> str:
    """What to call a provider in a timing line — the model or voice actually in
    use, because "think 16.2s" is only actionable once you know which model."""
    if provider is None:
        return "none"
    # `last_voice` first: a language-following voice picks per turn, and the
    # report has to name what actually spoke rather than what was configured.
    for attr in ("last_voice", "timing_name", "model", "model_name", "voice"):
        value = getattr(provider, attr, "")
        if isinstance(value, str) and value:
            extra = ""
            if getattr(provider, "device", ""):
                extra = f"/{provider.device}"
            return f"{value}{extra}"
    engine = getattr(provider, "_engine", "")
    return str(engine) if engine else provider.__class__.__name__


def _target_of(provider) -> str:
    """Where a provider was pointed, for an error message that can be acted on.

    "All connection attempts failed" is httpx's wording and it names no host, so
    on its own it cannot tell anybody whether their local server is down or a
    hosted one is unreachable. The provider knows; it just was not being asked.
    """
    for attr in ("base", "base_url", "endpoint"):
        value = getattr(provider, attr, "")
        if value:
            return str(value)
    for attr in ("voice_id", "model", "model_name"):
        value = getattr(provider, attr, "")
        if value:
            return str(value)
    return provider.__class__.__name__ if provider is not None else ""


def _failure_line(what: str, exc: Exception) -> str:
    """What the assistant SAYS when a part of itself is broken.

    Spoken out loud, so it is a sentence rather than a stack trace — but it says
    which part, because "please try again" on a server that is not running is
    advice that cannot work and wastes the listener's time."""
    name = type(exc).__name__.lower()
    if "connect" in name or "timeout" in name:
        return (f"I could not reach {what}. It looks like the server is not "
                f"running or the address is wrong — the details are in the log.")
    return f"Something went wrong with {what}. The details are in the log."


def _pcm_of(audio: Any) -> bytes:
    """The raw samples out of whatever `send_realtime_input` was handed.

    THIS IS WHERE THE ENGINE FIRST MET THE REAL CALLER AND LOST.
        main.py sends `audio=types.Blob(data=..., mime_type=...)` — an SDK
        object, because that is what the Live API wants. Every test here had
        passed a plain dict, so the engine read a dict, got a Blob, took `len()`
        of it, and raised.

        That exception is not survivable where it happens: `_send_realtime` is a
        member of the session's TaskGroup, so one TypeError cancels the receive
        loop, the microphone, playback and every monitor with it, and the connect
        loop starts over. The symptom is an assistant that reconnects every few
        seconds, reloads its speech model each time, and comes back asleep — with
        nothing in the log to say why.

        The lesson is not "handle Blob". It is that a contract written against
        the caller has to be tested against the caller.
    """
    if audio is None:
        return b""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return bytes(audio)
    data = audio.get("data") if isinstance(audio, dict) else getattr(audio, "data", None)
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, str):
        # Some SDK paths carry base64 rather than raw bytes.
        import base64
        try:
            return base64.b64decode(data, validate=True)
        except ValueError:
            return b""
    return b""


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") == "text").strip()
    return ""


def _stringify(value: Any) -> str:
    """A tool's result, as the string a chat API expects."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _parse_prompt_call(text: str, known: set[str]) -> Optional[FunctionCall]:
    """Recognize a tool call only when it occupies the whole model reply."""
    chunk = (text or "").strip()
    fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", chunk,
                         re.IGNORECASE | re.DOTALL)
    if fence:
        chunk = fence.group(1).strip()
    if not chunk.startswith("{"):
        return None
    try:
        obj = json.loads(chunk)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None
    name = str(obj.get("tool") or obj.get("name") or "").strip()
    if name not in known:
        return None
    args = obj.get("args", {})
    if not isinstance(args, dict):
        return FunctionCall(id=f"call_{name}", name=name,
                            argument_error="Send a valid JSON object for the tool arguments.")
    return FunctionCall(id=f"call_{name}", name=name, args=args)


def _make(cfg: dict) -> PipelineEngine:
    """Built from the ids stored in the panel, resolved through the registry."""
    from memory.config_manager import get_provider_config
    from . import registry

    def part(slot: str):
        pid = str(cfg.get(slot) or "").strip()
        return registry.build(pid, get_provider_config(pid)) if pid else None

    llm = part("llm")
    if llm is None:
        raise RuntimeError("the pipeline engine needs a language model")
    return PipelineEngine(llm, part("stt"), part("tts"),
                          config=cfg.get("live_config"), log=cfg.get("log"))


PROVIDER = {
    "id": "pipeline",
    "kind": "engine",
    "label": "Local pipeline",
    "hint": "Speech recognition, a language model and speech synthesis, assembled",
    "requires": (),
    "needs": (),        # its parts are chosen in the panel, not typed in
    "caps": {},         # taken from whatever fills its slots
    "factory": _make,
}
