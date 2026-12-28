"""Ordered tool execution alongside the realtime audio receiver."""
from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from contextvars import ContextVar

from core import outcome
from core.sandbox import CancellationToken, ExecutionCancelled


MAX_CALLS_PER_TURN = 12
MAX_ARGUMENT_CHARS = 32_000
_MAX_PENDING_BATCHES = 8
_MAX_RECEIPTS = 128
tool_cancellation = ContextVar("voice_tool_cancellation", default=None)


def encode_tool_args(args) -> str:
    """Validate an argument envelope and serialize it for call deduplication."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("Send a valid JSON object for the tool arguments.")
    try:
        encoded = json.dumps(args, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Send a valid JSON object for the tool arguments.") from exc
    if len(encoded) > MAX_ARGUMENT_CHARS:
        raise ValueError("The tool arguments exceed the 32,000-character limit.")
    return encoded


class VoiceTools:
    def __init__(self, execute, deliver, failed, *, receipts=None):
        self._execute = execute
        self._deliver = deliver
        self._failed = failed
        self._queue = asyncio.Queue(maxsize=_MAX_PENDING_BATCHES)
        self._worker = None
        self._turn = {}
        self.receipts = receipts if receipts is not None else OrderedDict()
        self._cancelled = OrderedDict()
        self._active = None
        self._closed = False

    @property
    def busy(self):
        return self._worker is not None and not self._worker.done()

    def next_turn(self):
        self._turn = {}

    def cancel(self, ids):
        for call_id in ids:
            if call_id:
                self._remember(self._cancelled, call_id, None)
                # Resuming the provider session must not execute the same call
                # if cancellation arrived before the worker started it.
                self._remember(self.receipts, call_id, (None, None))
                if self._active and self._active[0] == call_id:
                    self._active[1].cancel("voice turn interrupted")

    def is_cancelled(self, call_id):
        return call_id in self._cancelled

    def submit(self, calls):
        if not calls or self._closed:
            return None
        start = not self.busy
        if start and self._worker is not None:
            self._worker.result()
        # Retain the turn at admission, even when the user begins speaking
        # again before a slow tool has returned its receipt.
        self._queue.put_nowait((calls, self._turn))
        if start:
            self._worker = asyncio.create_task(self._run(), name="voice-tool-worker")
            return self._worker
        return None

    async def close(self):
        self._closed = True
        if self._active:
            self._active[1].cancel("voice session ended")
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        while not self._queue.empty():
            self._queue.get_nowait()

    @staticmethod
    def _remember(cache, key, value):
        cache[key] = value
        cache.move_to_end(key)
        if len(cache) > _MAX_RECEIPTS:
            cache.popitem(last=False)

    async def _run(self):
        while not self._queue.empty():
            calls, turn = self._queue.get_nowait()
            receipts = []
            seen = set()
            discarded = False
            for call in calls:
                call_id = getattr(call, "id", None)
                if call_id in self._cancelled:
                    discarded = True
                    continue
                if call_id and call_id in seen:
                    continue
                seen.add(call_id)
                response = await self._resolve(call, call_id, turn)
                receipts.append((call_id, response))
            current = [response for call_id, response in receipts
                       if call_id not in self._cancelled]
            discarded = discarded or len(current) < len(receipts)
            await self._deliver(current, discarded)

    async def _resolve(self, call, call_id, turn):
        try:
            args = encode_tool_args(getattr(call, "args", None))
        except ValueError as exc:
            return self._failed(call, str(exc))
        signature = (call.name, args)
        if call_id and call_id in self.receipts:
            previous, response = self.receipts[call_id]
            if previous is None:
                return self._failed(call, "This tool call was cancelled. Check its state before retrying.",
                                    status=outcome.unverified)
            if signature != previous:
                return self._failed(call, "The tool call ID was reused with different arguments.")
            if response is None:
                return self._failed(call, "The previous session ended during this tool. Check its state before retrying.",
                                    status=outcome.unverified)
            return response
        if signature in turn:
            # Reuse the original receipt with the ID of this request.
            previous = turn[signature]
            response = previous.model_copy(update={"id": call_id})
        elif len(turn) >= MAX_CALLS_PER_TURN:
            return self._failed(call, "Tool limit reached. Summarize the available results and ask what to do next.")
        else:
            if call_id:
                self._remember(self.receipts, call_id, (signature, None))
            cancellation = CancellationToken()
            self._active = (call_id, cancellation)
            binding = tool_cancellation.set(cancellation)
            try:
                response = await self._execute(call)
            except PermissionError:
                response = self._failed(call, "Sign in as the owner to run this command.")
            except ExecutionCancelled:
                response = self._failed(call, "The tool was interrupted. Check its state before retrying.",
                                        status=outcome.unverified)
            except Exception:
                response = self._failed(call, "The tool stopped before returning a receipt. Check its state before retrying.",
                                        status=outcome.unverified)
            else:
                reason = self._receipt_error(response, call_id, call.name)
                if reason:
                    response = self._failed(call, reason, status=outcome.unverified)
            finally:
                tool_cancellation.reset(binding)
                self._active = None
            if cancellation.cancelled:
                return response
            turn[signature] = response
        if call_id:
            self._remember(self.receipts, call_id, (signature, response))
        return response

    @staticmethod
    def _receipt_error(receipt, call_id, name):
        if receipt is not None:
            if getattr(receipt, "id", None) != call_id or getattr(receipt, "name", None) != name:
                return "The tool returned a receipt for a different call. Check its state before retrying."
            payload = getattr(receipt, "response", None)
            if isinstance(payload, dict) and "result" in payload:
                payload = payload["result"]
            if isinstance(payload, str):
                payload = payload.strip()
            if getattr(receipt, "parts", None) or payload not in (None, "", {}):
                return None
        return "The tool returned no receipt. Check its state before retrying."
