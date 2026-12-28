"""Live server renewal notices retain conversation and clean up their deadline."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS
import traceback

from google.genai.types import FunctionResponse


def receiver(**globals_for_test):
    path=Path(__file__).resolve().parents[1]/'main.py'
    cls=next(n for n in ast.parse(path.read_text()).body if isinstance(n,ast.ClassDef) and n.name=='ZorvexLive')
    method=next(n for n in cls.body if getattr(n,'name','')=='_receive_audio')
    scope={'asyncio':asyncio,'traceback':traceback,**globals_for_test}
    exec(compile(ast.Module(body=[method],type_ignores=[]),str(path),'exec'),scope)
    return scope['_receive_audio']


def test_server_renewal_keeps_latest_handle_at_turn_boundary():
    async def scenario():
        notices=asyncio.Queue();reconnected=asyncio.Event();calls=[]
        class Session:
            async def receive(self):
                while True: yield await notices.get()
        app=NS(session=Session(),_clear_stall=lambda:None,_resume_handle='old',
               _turn_done_event=None,_interrupted=False,_last_out_logged='',_vision_close_pending=False)
        def reconnect(**kwargs): calls.append(kwargs);reconnected.set()
        app.request_reconnect=reconnect
        task=asyncio.create_task(receiver()(app))
        await notices.put(NS(data=None,tool_call=None,server_content=None,
            session_resumption_update=NS(resumable=True,new_handle='latest'),go_away=NS(time_left='30s')))
        await asyncio.sleep(0)
        assert not calls
        await notices.put(NS(data=None, tool_call=None, server_content=None,
                             session_resumption_update=NS(resumable=False, new_handle=None)))
        await notices.put(NS(data=None,tool_call=None,server_content=NS(
            interrupted=False,turn_complete=True,output_transcription=None,input_transcription=None)))
        await asyncio.sleep(0)
        assert not calls
        await notices.put(NS(data=None, tool_call=None, server_content=None,
                             session_resumption_update=NS(resumable=True, new_handle='after-turn')))
        await asyncio.wait_for(reconnected.wait(),1)
        assert app._resume_handle=='after-turn' and calls[0]['keep_context'] is True
        task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(scenario())


def test_server_renewal_deadline_and_cleanup():
    async def scenario(cancel):
        called=[];ready=asyncio.Event()
        class Session:
            async def receive(self):
                yield NS(data=None,tool_call=None,server_content=None,go_away=NS(time_left='1.04s'))
                ready.set();await asyncio.Event().wait()
        app=NS(session=Session(),_clear_stall=lambda:None,request_reconnect=lambda **kw:called.append(kw))
        task=asyncio.create_task(receiver()(app));await ready.wait()
        if cancel:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        await asyncio.sleep(.08)
        assert bool(called) is (not cancel)
        task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(scenario(False));asyncio.run(scenario(True))


def test_server_renewal_waits_for_speaker_buffer_before_first_audible_sample():
    async def scenario():
        events = asyncio.Queue()
        ready = asyncio.Event()
        renewed = asyncio.Event()

        class Session:
            async def receive(self):
                while True:
                    yield await events.get()

        app = NS(session=Session(), _clear_stall=lambda: None, _speaker_pending=True,
                 _resume_handle=None, _turn_done_event=None, _interrupted=False,
                 _last_out_logged="", _vision_close_pending=False,
                 request_reconnect=lambda **_: renewed.set())
        task = asyncio.create_task(receiver()(app))
        try:
            await events.put(NS(data=None, tool_call=None, server_content=None,
                                session_resumption_update=NS(resumable=True, new_handle="latest"),
                                go_away=NS(time_left="30s")))
            await events.put(NS(data=None, tool_call=None, server_content=NS(
                interrupted=False, turn_complete=True, output_transcription=None,
                input_transcription=None)))
            asyncio.get_running_loop().call_later(.075, ready.set)
            await ready.wait()
            assert not renewed.is_set()
            app._speaker_pending = False
            await asyncio.wait_for(renewed.wait(), 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_pending_playback_renewal_waits_for_a_new_tool_batch():
    async def scenario():
        responses = asyncio.Queue()
        audio = asyncio.Queue()
        audio.put_nowait(b'last sound')
        tool_started = asyncio.Event()
        tool_finished = asyncio.Event()
        tool_released = asyncio.Event()
        renewed = asyncio.Event()

        class Session:
            async def receive(self):
                while True:
                    yield await responses.get()

            async def send_tool_response(self, **_):
                tool_finished.set()

        async def execute(call):
            tool_started.set()
            await tool_released.wait()
            return FunctionResponse(name=call.name, response={'result': 'observed result'})

        async def flush_vision():
            pass

        app = NS(session=Session(), _clear_stall=lambda: None, audio_in_queue=audio,
                 _turn_done_event=None, _interrupted=False, _last_out_logged='',
                 _vision_close_pending=False, _execute_tool=execute, _resume_handle=None,
                 _flush_pending_vision=flush_vision, request_reconnect=lambda **_: renewed.set())
        turn_end = NS(data=None, tool_call=None, server_content=NS(
            interrupted=False, turn_complete=True, output_transcription=None, input_transcription=None))
        task = asyncio.create_task(receiver()(app))
        try:
            responses.put_nowait(NS(data=None, tool_call=None, server_content=None,
                                    go_away=NS(time_left='30s'),
                                    session_resumption_update=NS(resumable=True, new_handle='saved')))
            responses.put_nowait(turn_end)
            responses.put_nowait(NS(data=None, server_content=None,
                                    tool_call=NS(function_calls=[NS(name='probe')])))
            await asyncio.wait_for(tool_started.wait(), 1)
            audio.get_nowait()
            await asyncio.sleep(.08)
            assert not renewed.is_set()
            tool_released.set()
            await asyncio.wait_for(tool_finished.wait(), 1)
            responses.put_nowait(turn_end)
            await asyncio.wait_for(renewed.wait(), 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_receiver_handles_provider_cancellation_while_a_tool_is_running():
    from core.voice_tools import tool_cancellation

    async def scenario():
        messages = asyncio.Queue()
        started, interrupted, delivered = (asyncio.Event() for _ in range(3))
        executed, receipts = [], []

        class Session:
            async def receive(self):
                while True:
                    yield await messages.get()

            async def send_tool_response(self, *, function_responses):
                receipts.extend(function_responses)
                delivered.set()

        async def execute(call):
            executed.append(call.id)
            if call.id == 'slow':
                token = tool_cancellation.get()
                started.set()
                while not token.cancelled:
                    await asyncio.sleep(0)
                interrupted.set()
                token.check()
            return FunctionResponse(id=call.id, name=call.name, response={'result': call.id})

        async def no_image():
            pass

        app = NS(session=Session(), _clear_stall=lambda: None,
                 _execute_tool=execute, _flush_pending_vision=no_image)
        task = asyncio.create_task(receiver()(app))
        try:
            messages.put_nowait(NS(data=None, server_content=None, tool_call=NS(function_calls=[
                NS(name='probe', id='slow'), NS(name='change', id='queued')])))
            await asyncio.wait_for(started.wait(), 1)
            messages.put_nowait(NS(data=None, server_content=None, tool_call=None,
                                    tool_call_cancellation=NS(ids=['slow', 'queued'])))
            await asyncio.wait_for(interrupted.wait(), 1)
            messages.put_nowait(NS(data=None, server_content=None, tool_call=NS(function_calls=[
                NS(name='next', id='next')])))
            await asyncio.wait_for(delivered.wait(), 1)
            assert executed == ['slow', 'next']
            [receipt] = receipts
            assert (receipt.id, receipt.response) == ('next', {'result': 'next'})
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_resumed_session_does_not_replay_a_tool_with_an_unknown_outcome():
    from core import outcome
    from core.voice_tools import VoiceTools

    async def scenario():
        started = asyncio.Event()
        delivered = []

        async def execute(_):
            started.set()
            await asyncio.Event().wait()

        async def receive_results(results, _):
            delivered.extend(results)

        def failure(call, reason, *, status=outcome.failed):
            return status(call.name, reason)

        call = NS(id='provider-call', name='change', args={})
        original = VoiceTools(execute, receive_results, failure)
        original.submit([call])
        await asyncio.wait_for(started.wait(), 1)
        await original.close()

        async def unexpected(_):
            raise AssertionError('Replayed a tool with an unknown outcome')

        resumed = VoiceTools(unexpected, receive_results, failure, receipts=original.receipts)
        await asyncio.wait_for(resumed.submit([call]), 1)
        assert len(delivered) == 1
        assert delivered[0].startswith('status=unverified action=change')
        assert 'previous session ended' in delivered[0]

    asyncio.run(scenario())


def test_voice_worker_keeps_missing_and_invalid_receipts_distinct():
    from core import outcome
    from core.voice_tools import VoiceTools

    async def scenario():
        attempted = []
        delivered = []

        async def execute(call):
            attempted.append(call.id)

        async def receive_results(results, discarded):
            delivered.extend(results)

        def failure(call, reason, *, status=outcome.failed):
            return status(call.name, reason)

        voice = VoiceTools(execute, receive_results, failure)
        await voice.submit([NS(id='probe', name='inspect', args={})])
        await voice.submit([NS(id='probe', name='inspect', args=[])])
        assert attempted == ['probe']
        assert delivered[0].startswith('status=unverified action=inspect')
        assert delivered[1].startswith('status=failed action=inspect')
        await voice.close()

    asyncio.run(scenario())


def test_voice_worker_replaces_mismatched_and_empty_receipts_before_replay():
    from core import outcome
    from core.voice_tools import VoiceTools

    async def scenario():
        attempted, delivered = [], []

        async def execute(call):
            attempted.append(call.id)
            if call.id == 'draft-whatsapp':
                return FunctionResponse(id='other-call', name=call.name, response={'result': 'unrelated'})
            if call.id == 'draft-telegram':
                return FunctionResponse(id=call.id, name='other-tool', response={'result': 'unrelated'})
            return FunctionResponse(id=call.id, name=call.name, response={'result': ' '})

        async def receive_results(results, discarded):
            assert not discarded
            delivered.extend(results)

        def failure(call, reason, *, status=outcome.failed):
            return FunctionResponse(id=call.id, name=call.name, response={'result': status(call.name, reason)})

        calls = [NS(id=call_id, name='send_message', args={'platform': platform})
                 for call_id, platform in [('draft-whatsapp', 'whatsapp'), ('draft-telegram', 'telegram'),
                                           ('other', 'email')]]
        voice = VoiceTools(execute, receive_results, failure)
        try:
            await voice.submit(calls)
            await voice.submit(calls)
            assert attempted == [call.id for call in calls]
            assert [receipt.id for receipt in delivered] == attempted * 2
            for receipt in delivered:
                assert receipt.name == 'send_message'
                assert receipt.response['result'].startswith('status=unverified action=send_message')
                assert 'unrelated' not in receipt.response['result']
        finally:
            await voice.close()

    asyncio.run(scenario())


def test_voice_worker_discards_cancelled_batch_and_blocks_replay_after_resumption():
    from core import outcome
    from core.voice_tools import VoiceTools

    async def scenario():
        delivered = []

        attempted = []

        async def execute(call):
            attempted.append(call.id)

        async def receive_results(results, discarded):
            delivered.append((results, discarded))

        def failure(call, reason, *, status=outcome.failed):
            return status(call.name, reason)

        call = NS(id='probe', name='inspect', args={})
        voice = VoiceTools(execute, receive_results, failure)
        worker = voice.submit([call])
        voice.cancel(['probe'])
        await worker
        assert delivered == [([], True)]
        await voice.close()

        resumed = VoiceTools(execute, receive_results, failure, receipts=voice.receipts)
        await resumed.submit([call])
        assert attempted == []
        [receipt], discarded = delivered[-1]
        assert receipt.startswith('status=unverified action=inspect')
        assert not discarded
        await resumed.close()

    asyncio.run(scenario())


def test_live_38_sends_capture_inside_the_matching_tool_receipt():
    async def scenario():
        delivered = asyncio.Event()
        responses = []
        marked = []

        class Session:
            async def receive(self):
                yield NS(data=None, server_content=None, tool_call=NS(function_calls=[
                    NS(name='screen_process', id='image-1', args={'display': 0}),
                    NS(name='screen_process', id='image-2', args={'display': 1}),
                ]))
                await asyncio.Event().wait()

            async def send_tool_response(self, *, function_responses):
                responses.extend(function_responses)
                delivered.set()

        async def execute(call):
            if call.id == 'image-1':
                app._pending_vision = (b'synthetic', 'image/jpeg', 'What color?', 'screen', call.id)
            return FunctionResponse(id=call.id, name=call.name, response={'result': 'capture result'})

        async def no_second_turn():
            raise AssertionError('The attachment should travel with its tool receipt')

        model = 'gemini-3.8-live'
        app = NS(session=Session(), _clear_stall=lambda: None,
                 _execute_tool=execute, _flush_pending_vision=no_second_turn,
                 _live_model=model, _mark_vision_delivered=lambda: marked.append(True))
        task = asyncio.create_task(receiver(_gemini=NS(LOW_LATENCY_LIVE_MODEL=model))(app))
        try:
            await asyncio.wait_for(delivered.wait(), 1)
            assert responses[0].parts[0].inline_data.data == b'synthetic'
            assert responses[0].response['question'] == 'What color?'
            assert responses[1].parts is None
            assert app._pending_vision is None
            assert marked == [True]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
