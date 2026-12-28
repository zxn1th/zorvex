import asyncio
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

from providers.base import FunctionCall
from providers.llm_auto import AutoLLM
from providers.registry import get_declaration


class Fake:
    def __init__(self, cfg):
        self.base = cfg['base_url']
        self.key = cfg['api_key']
        self.caps = {'vision': cfg['vision']}
        self.fail = False
        self.partial = None
        self.stall = False
        self.closed = False
        self.requests = []
        self.order = None

    @property
    def calls(self):
        return len(self.requests)

    def record_request(self, messages):
        self.requests.append(messages)
        if self.order is not None:
            self.order.append(self.key)

    def complete(self, messages, *_args, **_kwargs):
        self.record_request(messages)
        if self.fail:
            raise RuntimeError('private-key-error')
        return 'ok', []

    async def chat(self, messages, *_args, **_kwargs):
        self.record_request(messages)
        try:
            if self.stall:
                yield {'text': ''}
                await asyncio.Event().wait()
            if self.partial:
                yield self.partial
                raise RuntimeError('lost')
            if self.fail:
                raise RuntimeError('private-key-error')
            yield {'text': 'ok'}
        finally:
            self.closed = True


class AutoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch('providers.llm_auto.OpenAICompatLLM', Fake))
        self.enterContext(patch.dict(os.environ, {'GEMINI_API_KEY': '', 'GEMINI_BACKUP_API_KEY': ''}))
        self.settings = {
            'free_only': False, 'preferred': 'nvidia',
            'nvidia_key': 'nvidia-test-key', 'nvidia_model': 'a',
            'openrouter_key': 'openrouter-test-key', 'openrouter_model': 'b', 'openrouter_vision': True,
        }
        self.router = AutoLLM(self.settings)

    def router_with_gemini(self):
        return AutoLLM({**self.settings, 'gemini_api_key': 'gemini-test-key',
                        'gemini_backup_api_key': 'backup-test-key'})

    def test_separate_keys_and_fallback_cooldown(self):
        first = self.router.clients['nvidia']
        second = self.router.clients['openrouter']
        self.assertEqual((first.key, second.key), ('nvidia-test-key', 'openrouter-test-key'))
        first.fail = True
        self.assertEqual(self.router.complete([])[0], 'ok')
        self.router.complete([])
        self.assertEqual(first.calls, 1)
        self.assertEqual(second.calls, 2)

    def test_completion_fails_over_through_both_gemini_keys(self):
        router = self.router_with_gemini()
        order = []
        for name, client in router.clients.items():
            client.order = order
            client.fail = name != 'gemini'

        self.assertEqual(router.complete([{'role': 'user', 'content': 'Continue my research'}]), ('ok', []))
        self.assertEqual(order, ['nvidia-test-key', 'openrouter-test-key', 'backup-test-key', 'gemini-test-key'])

    def test_images_route_only_to_capable_model(self):
        router = self.router_with_gemini()
        images = [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,x'}},
        ]}]
        self.assertEqual(router.candidates(images), ['openrouter', 'gemini_backup', 'gemini'])
        router.clients['openrouter'].fail = True

        self.assertEqual(router.complete(images), ('ok', []))
        self.assertEqual(router.clients['nvidia'].calls, 0)
        self.assertEqual(router.clients['gemini_backup'].requests, [images])
        self.assertEqual(router.clients['gemini'].calls, 0)

    async def test_stream_fallback_before_output(self):
        self.router.clients['nvidia'].fail = True
        self.assertEqual([event async for event in self.router.chat([])], [{'text': 'ok'}])

    async def test_stream_fallback_closes_stalled_provider_before_first_reply(self):
        first = self.router.clients['nvidia']
        first.stall = True
        user_turn = [{'role': 'user', 'content': 'Go on'}]
        with patch('providers.llm_auto._FIRST_REPLY_TIMEOUT', 0.05):
            received = [event async for event in self.router.chat(user_turn)]

        self.assertEqual(received, [{'text': 'ok'}])
        self.assertTrue(first.closed)
        self.assertEqual(self.router.clients['openrouter'].requests, [user_turn])

    async def test_google_signatures_only_reach_google_and_original_history_is_unchanged(self):
        router = self.router_with_gemini()
        router.clients['nvidia'].fail = True
        router.clients['openrouter'].fail = True
        signed = {'google': {'thought_signature': 'opaque-provider-signature'}}
        messages = [
            {'role': 'assistant', 'tool_calls': [
                {'id': 'signed', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'},
                 'extra_content': signed},
                {'id': 'parallel', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}},
            ]},
            {'role': 'tool', 'tool_call_id': 'signed', 'content': 'Earlier source'},
            {'role': 'tool', 'tool_call_id': 'parallel', 'content': 'Another source'},
            {'role': 'assistant', 'tool_calls': [
                {'id': 'foreign', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}},
            ]},
            {'role': 'tool', 'tool_call_id': 'foreign', 'content': 'Current evidence'},
        ]
        original = deepcopy(messages)

        self.assertEqual([event async for event in router.chat(messages)], [{'text': 'ok'}])
        for name in ('nvidia', 'openrouter'):
            wire = router.clients[name].requests[0]
            self.assertNotIn('extra_content', wire[0]['tool_calls'][0])
            self.assertEqual(wire[1:3], original[1:3])
        google_wire = router.clients['gemini_backup'].requests[0]
        self.assertEqual(google_wire[0]['tool_calls'][0]['extra_content'], signed)
        self.assertNotIn('extra_content', google_wire[0]['tool_calls'][1])
        self.assertEqual(google_wire[3]['tool_calls'][0]['extra_content'],
                         {'google': {'thought_signature': 'skip_thought_signature_validator'}})
        self.assertEqual(messages, original)

    async def test_no_replay_after_partial_output(self):
        self.router.clients['nvidia'].partial = {'text': 'first'}
        with self.assertRaisesRegex(RuntimeError, 'partial answer'):
            async for _ in self.router.chat([]):
                pass
        self.assertEqual(self.router.clients['openrouter'].calls, 0)

    async def test_no_provider_replay_after_tool_calls_are_emitted(self):
        router = self.router_with_gemini()
        call = FunctionCall('first-call', 'lookup', {'query': 'research source'})
        router.clients['nvidia'].partial = {'tool_calls': [call]}
        received = []
        with self.assertRaisesRegex(RuntimeError, 'partial answer'):
            async for event in router.chat([]):
                received.append(event)

        self.assertEqual(received, [{'tool_calls': [call]}])
        self.assertTrue(router.clients['nvidia'].closed)
        self.assertTrue(all(client.calls == 0 for name, client in router.clients.items() if name != 'nvidia'))
    def test_errors_do_not_expose_provider_details(self):
        for client in self.router.clients.values():client.fail=True
        with self.assertRaises(RuntimeError) as exc:self.router.complete([])
        self.assertNotIn('private-key-error',str(exc.exception))
    def test_registry(self):
        self.assertEqual(get_declaration('auto_cloud')['kind'],'llm')

class FreeDefaultsTests(unittest.TestCase):
    def test_paid_model_rejected(self):
        with self.assertRaises(ValueError):
            AutoLLM({'openrouter_key':'test','openrouter_model':'paid/model'})

    def test_keys_only_select_free_router(self):
        with patch('providers.llm_auto.OpenAICompatLLM', Fake):
            router=AutoLLM({'openrouter_key':'test'})
            self.assertIn('openrouter',router.clients)
            self.assertTrue(router.clients['openrouter'].caps['vision'])
            self.assertEqual(router.preferred,'openrouter')
