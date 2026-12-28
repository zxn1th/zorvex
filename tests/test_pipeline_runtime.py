"""Bounded local tool execution and provider privacy regressions."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.gemini_models import GEMINI_HYDROGEN_MODEL
from providers.base import FunctionCall
from providers.engine_pipeline import PipelineEngine, _MAX_TOOL_ROUNDS
from providers.llm_openai import CATALOG, OpenAICompatLLM, PRESETS, _ToolCallBuffer
from providers.schema import to_prompt


def test_hydrogen_preset_uses_exact_model_and_compatible_reasoning_level():
    preset = next(entry["values"] for entry in CATALOG if entry["id"] == "gemini")
    hydrogen = OpenAICompatLLM(preset)
    assert hydrogen._body([], None, True, None) == {
        "model": "gemini-4-hydrogen", "messages": [], "stream": True,
        "reasoning_effort": "low",
    }
    flash_lite = OpenAICompatLLM(dict(preset, model="gemini-3.5-flash-lite"))
    assert flash_lite._body([], None, True, None)["reasoning_effort"] == "minimal"
    other_endpoint = OpenAICompatLLM({"base_url": PRESETS["Ollama"],
                                     "model": GEMINI_HYDROGEN_MODEL})
    assert "reasoning_effort" not in other_endpoint._body([], None, True, None)


def test_prompt_tool_schema_preserves_enum_options():
    decl = {"name": "compose", "parameters": {"type": "OBJECT", "properties": {
        "platform": {"type": "STRING", "enum": ["whatsapp", "telegram"]},
        "route": {"type": "STRING", "enum": ["auto", "native", "web"]},
    }, "required": ["platform"]}}
    prompt = to_prompt([decl])
    assert 'platform: string ["whatsapp", "telegram"]' in prompt
    assert 'route?: string ["auto", "native", "web"]' in prompt


class Config:
    system_instruction = "You are Zorvex."
    tools = [{"function_declarations": [{
        "name": "inspect", "description": "Read local evidence",
        "parameters": {"type": "OBJECT", "properties": {}},
    }]}]


class PipelineRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def complete_turn(self, engine, *, inject_stale=False):
        executed = []
        async def consume():
            async for message in engine.receive():
                if message.tool_call:
                    calls = message.tool_call.function_calls
                    if inject_stale and executed:
                        old = executed[-1]
                        before = list(engine._history)
                        await engine.send_tool_response(function_responses=[
                            SimpleNamespace(id=old.id, name=old.name, response="stale result")])
                        self.assertEqual(engine._history, before)
                        self.assertEqual(set(engine._awaiting), {call.id for call in calls})
                    executed.extend(calls)
                    await engine.send_tool_response(function_responses=[
                        SimpleNamespace(id=call.id, name=call.name, response={"result": "observed"})
                        for call in calls
                    ])
                if message.server_content and message.server_content.turn_complete:
                    return
        consumer = asyncio.create_task(consume())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
            await asyncio.wait_for(consumer, timeout=2)
            return executed
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
            await engine.close()

    async def test_stubborn_model_cannot_generate_forever(self):
        class Stubborn:
            caps = {"tools": True, "tool_format": "openai"}
            count = 0
            offered = []
            async def chat(self, messages, tools=None):
                self.count += 1
                self.offered.append(tools)
                yield {"tool_calls": [FunctionCall(str(self.count), "inspect", {})]}
        llm = Stubborn()
        executed = await self.complete_turn(PipelineEngine(llm, config=Config()))
        self.assertEqual(len(executed), 1)
        self.assertLessEqual(llm.count, _MAX_TOOL_ROUNDS + 2)
        self.assertIsNone(llm.offered[-1])

    async def test_identical_calls_in_one_response_execute_once(self):
        class Duplicate:
            caps = {"tools": True, "tool_format": "openai"}
            count = 0
            async def chat(self, messages, tools=None):
                self.count += 1
                if self.count == 1:
                    yield {"tool_calls": [FunctionCall("one", "inspect", {}),
                                          FunctionCall("two", "inspect", {})]}
                else:
                    yield {"text": "Observed."}
        executed = await self.complete_turn(PipelineEngine(Duplicate(), config=Config()))
        self.assertEqual(len(executed), 1)
        self.assertEqual(executed[0].name, "inspect")

    async def test_gemini_signed_parallel_calls_preserve_order_and_block_malformed_arguments(self):
        class SignedBatch:
            caps = {"tools": True, "tool_format": "openai"}
            seen = []

            async def chat(self, messages, tools=None):
                self.seen.append(messages)
                if len(self.seen) == 1:
                    buffer = _ToolCallBuffer()
                    buffer.feed([
                        {"id": "gemini-bad", "function": {"name": "inspect", "arguments": "garbage"},
                         "extra_content": {"google": {"thought_signature": "opaque"}}},
                        {"id": "gemini-good", "function": {"name": "inspect", "arguments": "{ "}},
                        {"id": "gemini-hidden", "function": {"name": "unlisted", "arguments": "{}"}},
                    ])
                    buffer.feed([{"id": "gemini-good", "function": {"arguments": "}"}}])
                    yield {"tool_calls": buffer.drain()}
                else:
                    yield {"text": "Observed."}

        llm = SignedBatch()
        executed = await self.complete_turn(PipelineEngine(llm, config=Config()))
        self.assertEqual(len(executed), 1)
        self.assertEqual(executed[0].args, {})
        self.assertNotEqual(executed[0].id, "gemini-good")
        batch = llm.seen[1][-4]["tool_calls"]
        self.assertEqual(batch[0]["extra_content"], {"google": {"thought_signature": "opaque"}})
        self.assertEqual(batch[1]["function"]["arguments"], "{ }")
        expected_ids = ["gemini-bad", "gemini-good", "gemini-hidden"]
        self.assertEqual([item["id"] for item in batch], expected_ids)
        failed, succeeded, hidden = llm.seen[1][-3:]
        self.assertEqual([item["tool_call_id"] for item in (failed, succeeded, hidden)], expected_ids)
        self.assertIn("status=failed", failed["content"])
        self.assertEqual(succeeded["content"], "observed")
        self.assertIn("declared for the current session", hidden["content"])

    async def test_same_provider_id_for_distinct_calls_has_unique_history_pairs(self):
        class ReusedIds:
            caps = {"tools": True, "tool_format": "openai"}
            count = 0
            seen = []
            async def chat(self, messages, tools=None):
                self.count += 1
                self.seen.append(messages)
                if self.count == 1:
                    yield {"tool_calls": [FunctionCall("reused", "inspect", {"index": 1}),
                                          FunctionCall("reused", "inspect", {"index": 2})]}
                elif self.count == 2:
                    yield {"tool_calls": [FunctionCall("reused", "inspect", {"index": 3})]}
                else:
                    yield {"text": "Observed."}
        llm = ReusedIds()
        executed = await self.complete_turn(
            PipelineEngine(llm, config=Config()), inject_stale=True)
        self.assertEqual(len(executed), 3)
        self.assertEqual(len({call.id for call in executed}), 3)
        history = llm.seen[-1]
        requested = [call["id"] for entry in history
                     for call in entry.get("tool_calls", [])]
        answered = [entry["tool_call_id"] for entry in history if entry["role"] == "tool"]
        self.assertEqual(requested, answered)
        self.assertEqual(requested, [call.id for call in executed])

    async def test_unknown_and_duplicate_results_do_not_restart_turn(self):
        engine = PipelineEngine(object())
        with patch.object(engine, "_queue_generation") as start:
            await engine.send_tool_response(function_responses=[
                SimpleNamespace(id="stale", name="inspect", response="old")])
            start.assert_not_called()
            self.assertEqual(engine._history, [])
            engine._awaiting = {"current": "inspect"}
            response = SimpleNamespace(id="current", name="inspect", response="observed")
            await engine.send_tool_response(function_responses=[response, response])
            self.assertEqual(start.call_count, 1)
            self.assertEqual(len(engine._history), 1)
        await engine.close()

    async def test_missing_or_mismatched_receipts_are_unverified(self):
        engine = PipelineEngine(object())
        engine._awaiting = {"missing": "inspect", "mismatch": "inspect"}
        with patch.object(engine, "_queue_generation"):
            await engine.send_tool_response(function_responses=[
                SimpleNamespace(id="missing", name="inspect", response={"result": None}),
                SimpleNamespace(id="mismatch", name="different", response={"result": "unrelated"}),
            ])
        missing, mismatch = [entry["content"] for entry in engine._history]
        self.assertIn("status=unverified action=inspect", missing)
        self.assertIn("status=unverified action=inspect", mismatch)
        self.assertNotIn("unrelated", mismatch)
        await engine.close()

    async def test_prompt_tool_does_not_execute_non_object_arguments(self):
        class Model:
            caps = {"tools": True, "tool_format": "prompt"}
            seen = []

            async def chat(self, messages, tools=None):
                self.seen.append(deepcopy(messages))
                if len(self.seen) == 1:
                    yield {"text": '{"tool":"inspect","args":[]}'}
                else:
                    yield {"text": "The arguments need correction."}

        llm = Model()
        executed = await self.complete_turn(PipelineEngine(llm, config=Config()))
        self.assertEqual(executed, [])
        self.assertIn("status=failed action=inspect", llm.seen[-1][-1]["content"])

    async def test_prompt_tool_example_in_prose_does_not_execute(self):
        class Model:
            caps = {"tools": True, "tool_format": "prompt"}

            async def chat(self, messages, tools=None):
                if messages[-1]["role"] == "tool":
                    yield {"text": "Finished."}
                else:
                    yield {"text": 'Here is an example.\n```json\n{"tool":"inspect","args":{}}\n```'}

        executed = await self.complete_turn(PipelineEngine(Model(), config=Config()))
        self.assertEqual(executed, [])

    async def test_tool_continuation_waits_for_provider_stream_cleanup(self):
        closing, allow_close, continued = (asyncio.Event() for _ in range(3))

        class ToolStream:
            events = iter([{"tool_calls": [FunctionCall("provider-id", "inspect", {})]}])

            def __aiter__(self):
                return self

            async def __anext__(self):
                item = next(self.events, None)
                if item is None:
                    raise StopAsyncIteration
                return item

            async def aclose(self):
                closing.set()
                await allow_close.wait()

        class Model:
            caps = {"tools": True, "tool_format": "openai"}

            def chat(self, messages, tools=None):
                if messages[-1]["role"] == "user":
                    return ToolStream()
                return self.finish()

            async def finish(self):
                continued.set()
                yield {"text": "Observed."}

        engine = PipelineEngine(Model(), config=Config())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
            message = await asyncio.wait_for(engine._queue.get(), 1)
            await asyncio.wait_for(closing.wait(), 1)
            call = message.tool_call.function_calls[0]
            await engine.send_tool_response(function_responses=[SimpleNamespace(
                id=call.id, name=call.name, response="observed")])
            await asyncio.sleep(0)
            self.assertFalse(continued.is_set())
            allow_close.set()
            await asyncio.wait_for(continued.wait(), 1)
        finally:
            await engine.close()

    async def test_new_turn_waits_for_all_tool_results_before_generation(self):
        class PendingTools:
            caps = {"tools": True, "tool_format": "openai"}
            count = 0
            seen = []
            async def chat(self, messages, tools=None):
                self.count += 1
                self.seen.append(messages)
                if self.count == 1:
                    yield {"tool_calls": [FunctionCall("same", "inspect", {"index": 1}),
                                          FunctionCall("same", "inspect", {"index": 2})]}
                else:
                    yield {"text": "Observed and answered."}
        llm = PendingTools()
        engine = PipelineEngine(llm, config=Config())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
            message = await asyncio.wait_for(engine._queue.get(), timeout=1)
            calls = message.tool_call.function_calls
            await engine.send_client_content(turns={"parts": [{"text": "Then summarize"}]})
            await asyncio.sleep(0)
            self.assertEqual(llm.count, 1)
            self.assertEqual([entry["role"] for entry in engine._history], ["user", "assistant"])
            for index, call in enumerate(calls):
                await engine.send_tool_response(function_responses=[SimpleNamespace(
                    id=call.id, name=call.name, response="observed")])
                if index == 0:
                    await asyncio.sleep(0)
                    self.assertEqual(llm.count, 1)
            async def finish():
                async for message in engine.receive():
                    if message.server_content and message.server_content.turn_complete:
                        return
            await asyncio.wait_for(finish(), timeout=1)
            self.assertEqual(llm.count, 2)
            history = llm.seen[-1]
            self.assertEqual([entry["role"] for entry in history],
                             ["system", "user", "assistant", "tool", "tool", "user"])
            self.assertEqual(history[-1]["content"], "Then summarize")
        finally:
            await engine.close()

    async def test_tool_image_reaches_the_first_continuation_without_resetting_its_budget(self):
        class VisionModel:
            caps = {"tools": True, "tool_format": "openai", "vision": True}
            seen = []

            async def chat(self, messages, tools=None):
                self.seen.append(deepcopy(messages))
                if len(self.seen) == 1:
                    yield {"tool_calls": [FunctionCall("provider-id", "inspect", {})]}
                else:
                    yield {"text": "The image is available."}

        model = VisionModel()
        engine = PipelineEngine(model, config=Config())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Inspect the image"}]})
            request = await asyncio.wait_for(engine._queue.get(), 1)
            call = request.tool_call.function_calls[0]
            await engine.send_client_content(turns={"parts": [
                {"inline_data": {"mime_type": "image/jpeg", "data": "eA=="}},
            ]}, tool_continuation=True)
            await engine.send_tool_response(function_responses=[SimpleNamespace(
                id=call.id, name=call.name, response={"result": "Image captured"})])
            await asyncio.wait_for(engine._gen, 1)
            receipt, image = model.seen[1][-2:]
            self.assertEqual(receipt["tool_call_id"], call.id)
            self.assertEqual(image["content"][0]["type"], "image_url")
            self.assertEqual(engine._rounds, 1)
        finally:
            await engine.close()

    async def test_close_joins_cancelled_provider_and_discards_microphone(self):
        cleaned = asyncio.Event()
        async def generate():
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()
        engine = PipelineEngine(object())
        engine._gen = asyncio.create_task(generate())
        engine._mic = [b"private audio"]
        engine._mic_bytes = len(engine._mic[0])
        await asyncio.sleep(0)
        await engine.close()
        self.assertTrue(cleaned.is_set())
        self.assertTrue(engine._gen.done())
        self.assertEqual(engine._mic_bytes, 0)
        self.assertEqual(engine._mic, [])


class PipelinePrivacyTests(unittest.TestCase):
    def test_background_summary_uses_only_selected_pipeline(self):
        from core import gemini
        with patch("memory.config_manager.get_provider_mode", return_value="pipeline"), \
             patch("memory.config_manager.get_pipeline", return_value={"llm": "local"}), \
             patch.object(gemini, "_provider_call", return_value=SimpleNamespace(text="summary")) as call, \
             patch.object(gemini, "api_key") as key, patch.object(gemini, "client") as client:
            self.assertEqual(gemini.text("private history", gemini.SMART), "summary")
            self.assertEqual(call.call_args.args[0], gemini.PROVIDER_PREFIX + "local")
            key.assert_not_called()
            client.assert_not_called()

    def test_pipeline_failure_never_falls_through_to_gemini(self):
        from core import gemini
        with patch("memory.config_manager.get_provider_mode", return_value="pipeline"), \
             patch("memory.config_manager.get_pipeline", return_value={"llm": "local"}), \
             patch.object(gemini, "_provider_call", side_effect=ConnectionError("offline")), \
             patch.object(gemini, "api_key") as key, patch.object(gemini, "client") as client:
            self.assertIsNone(gemini.call("private history"))
            key.assert_not_called()
            client.assert_not_called()

    def test_grounding_and_unreadable_settings_do_not_send_data(self):
        from core import gemini
        with patch("memory.config_manager.get_provider_mode", return_value="pipeline"), \
             patch("memory.config_manager.get_pipeline", return_value={"llm": "local"}), \
             patch.object(gemini, "_provider_call") as provider, \
             patch.object(gemini, "client") as client:
            self.assertIsNone(gemini.call("search", gemini.SEARCH))
            provider.assert_not_called()
            client.assert_not_called()
        with patch("memory.config_manager.get_provider_mode", side_effect=ValueError("corrupt")), \
             patch.object(gemini, "client") as client:
            self.assertIsNone(gemini.call("private history"))
            client.assert_not_called()


class GeminiHydrogenRoutingTests(unittest.TestCase):
    def test_grounded_search_quota_does_not_disable_text_or_retry_the_search(self):
        from core import gemini
        model = "example-model"
        with patch("memory.config_manager.get_provider_mode", return_value="gemini"), \
             patch.object(gemini, "_provider_rungs", return_value=()), \
             patch.object(gemini, "_LADDERS", {gemini.SEARCH: (model,), gemini.SMART: (model,)}), \
             patch.object(gemini, "_cooldown", {}), patch.object(gemini, "_failure_counts", {}), \
             patch.object(gemini, "client") as client:
            generate = client.return_value.models.generate_content
            generate.side_effect = [RuntimeError("429 RESOURCE_EXHAUSTED"), SimpleNamespace(text="ready")]
            self.assertIsNone(gemini.call("Search", gemini.SEARCH, key="test-key"))
            self.assertIsNone(gemini.call("Another search", gemini.SEARCH, key="test-key"))
            self.assertEqual(generate.call_count, 1)
            self.assertEqual(gemini.text("Summarize", gemini.SMART, key="test-key"), "ready")
            self.assertEqual(generate.call_count, 2)

    def test_hydrogen_mode_pins_text_requests_and_preserves_grounded_search(self):
        from core import gemini
        from core.gemini_models import GEMINI_HYDROGEN_MODEL

        with patch("memory.config_manager.get_provider_mode", return_value="hydrogen"), \
             patch.object(gemini, "client") as client, \
             patch.object(gemini, "_provider_rungs") as sidecar, \
             patch.object(gemini, "_cooling", return_value=False), \
             patch.object(gemini, "_record_success"), \
             patch.object(gemini, "_record_failure", return_value=False):
            generate = client.return_value.models.generate_content
            generate.side_effect = [TimeoutError("offline"), SimpleNamespace(text="grounded result")]
            self.assertIsNone(gemini.call("Summarize.", key="test-key"))
            generate.assert_called_once_with(
                model=GEMINI_HYDROGEN_MODEL, contents="Summarize.",
                config={"thinking_config": {"thinking_level": "LOW"}},
            )
            sidecar.assert_not_called()

            config = {"tools": [{"google_search": {}}]}
            self.assertEqual(
                gemini.text("Search.", gemini.SEARCH, config=config, key="test-key"),
                "grounded result",
            )
            self.assertNotEqual(generate.call_args.kwargs["model"], GEMINI_HYDROGEN_MODEL)
            self.assertEqual(generate.call_args.kwargs["config"], config)

    def test_fast_hydrogen_respects_caller_config_without_mutation(self):
        from core import gemini
        from core.gemini_models import GEMINI_HYDROGEN_MODEL
        from google.genai.types import GenerateContentConfig, ThinkingConfig

        original = GenerateContentConfig(system_instruction="Return a short answer")
        explicit = original.model_copy(
            update={"thinking_config": ThinkingConfig(thinking_level="MEDIUM")}
        )
        with patch("memory.config_manager.get_provider_mode", return_value="hydrogen"), \
             patch.object(gemini, "client") as client, \
             patch.object(gemini, "_provider_rungs", return_value=()), \
             patch.object(gemini, "_cooling", return_value=False), \
             patch.object(gemini, "_record_success"):
            generate = client.return_value.models.generate_content
            gemini.call("One.", config=original, key="test-key")
            gemini.call("Two.", config=explicit, key="test-key")
            first, second = [call.kwargs for call in generate.call_args_list]
        self.assertEqual(first["model"], GEMINI_HYDROGEN_MODEL)
        self.assertEqual(first["config"].system_instruction, original.system_instruction)
        self.assertEqual(first["config"].thinking_config.thinking_level, "LOW")
        self.assertIsNone(original.thinking_config)
        self.assertIs(second["config"], explicit)


if __name__ == "__main__":
    unittest.main()
