"""Speech overlap, cancellation and conversational continuity without services."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from providers.base import FunctionCall
from providers.engine_pipeline import PipelineEngine


def test_elevenlabs_batches_ready_followups_without_delaying_first_audio(monkeypatch):
    from providers.tts_elevenlabs import ElevenLabsTTS

    async def scenario():
        opening_started = asyncio.Event()
        following_ready = asyncio.Event()
        requests = []

        class Model:
            caps = {}

            async def chat(self, messages, tools):
                yield {"text": "Opening sentence. "}
                await opening_started.wait()
                yield {"text": "Second sentence. Third sentence. "}
                following_ready.set()

        async def synth(text):
            requests.append(text)
            yield b"\0\0" * 480
            if text.startswith("Opening"):
                opening_started.set()
                await following_ready.wait()

        @asynccontextmanager
        async def open_streaming():
            yield synth

        voice = ElevenLabsTTS({})
        monkeypatch.setattr(voice, "open_streaming", open_streaming)
        engine = PipelineEngine(Model(), tts=voice)
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Reply, please."}]})
            assert (await asyncio.wait_for(engine._queue.get(), 1)).server_content.output_transcription.text
            assert (await asyncio.wait_for(engine._queue.get(), 1)).data == b"\0\0" * 480
            await asyncio.wait_for(engine._gen, 1)
            assert requests == ["Opening sentence.", "Second sentence. Third sentence."]
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_first_clause_reaches_audio_while_the_model_pauses_before_its_next_delta():
    async def scenario():
        resume = asyncio.Event()
        opening = "Start by opening the project folder,"
        ending = "then select its Python interpreter."

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                yield {"text": "<reas"}
                yield {"text": "oning>private notes</reason"}
                yield {"text": "ing>" + opening + " "}
                await resume.wait()
                yield {"text": ending}

        class Voice:
            async def speak(self, text):
                yield text.encode("utf-16le")

        engine = PipelineEngine(Model(), tts=Voice())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "How do I start?"}]})
            first = await asyncio.wait_for(engine._queue.get(), 1)
            assert first.server_content.output_transcription.text == opening
            pcm = await asyncio.wait_for(engine._queue.get(), 1)
            assert pcm.data.decode("utf-16le") == opening
            resume.set()
            await asyncio.wait_for(engine._gen, 1)
            assert engine._history[-1]["content"] == opening + " " + ending
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_model_streams_ahead_while_speech_remains_ordered():
    async def scenario():
        speaking, release, model_finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        spoken = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                yield {'text': 'First sentence. Second sentence. '}
                await speaking.wait()
                yield {'text': 'Third sentence.'}
                model_finished.set()

        class Voice:
            async def speak(self, text, **kwargs):
                spoken.append(text)
                if len(spoken) == 1:
                    speaking.set()
                    await release.wait()
                yield text.encode('utf-16le')

        engine = PipelineEngine(Model(), tts=Voice())
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'Tell me three things'}]})
            await asyncio.wait_for(model_finished.wait(), 1)
            assert spoken == ['First sentence.']
            assert not engine._gen.done()
            release.set()
            await asyncio.wait_for(engine._gen, 1)
            events = []
            while not engine._queue.empty():
                events.append(engine._queue.get_nowait())
            assert spoken == ['First sentence.', 'Second sentence.', 'Third sentence.']
            assert [msg.server_content.output_transcription.text for msg in events
                    if msg.server_content and msg.server_content.output_transcription] == spoken
            assert [msg.data for msg in events if msg.data] == [text.encode('utf-16le') for text in spoken]
            assert events[-1].server_content.turn_complete
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_batch_capable_voice_starts_immediately_and_combines_ready_sentences():
    async def scenario():
        started, release, model_finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sentences = ['First sentence.', 'Second sentence.', 'Third sentence.']
        spoken = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                yield {'text': ' '.join(sentences) + ' ' * 24}
                model_finished.set()

        class Voice:
            batch_sentences = True

            async def speak(self, text):
                spoken.append(text)
                if len(spoken) == 1:
                    started.set()
                    await release.wait()
                yield text.encode('utf-16le')

        engine = PipelineEngine(Model(), tts=Voice())
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'Tell me three things'}]})
            await asyncio.wait_for(started.wait(), 1)
            await asyncio.wait_for(model_finished.wait(), 1)
            assert spoken == [sentences[0]]
            release.set()
            await asyncio.wait_for(engine._gen, 1)
            assert spoken == [sentences[0], ' '.join(sentences[1:])]
            events = [engine._queue.get_nowait() for _ in range(engine._queue.qsize())]
            assert [msg.server_content.output_transcription.text for msg in events
                    if msg.server_content and msg.server_content.output_transcription] == sentences
            assert [msg.data for msg in events if msg.data] == [text.encode('utf-16le') for text in spoken]
            assert events[-1].server_content.turn_complete
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_backpressured_close_joins_voice_and_model_cleanup():
    async def scenario():
        speaking, voice_closed, model_closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        source_chunks = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                try:
                    for index in range(1000):
                        source_chunks.append(index)
                        yield {'text': f'Sentence number {index}. '}
                finally:
                    await asyncio.sleep(0)
                    model_closed.set()

        class Voice:
            async def speak(self, text, **kwargs):
                try:
                    speaking.set()
                    await asyncio.Event().wait()
                    yield b'unreachable'
                finally:
                    await asyncio.sleep(0)
                    voice_closed.set()

        engine = PipelineEngine(Model(), tts=Voice())
        await engine.send_client_content(turns={'parts': [{'text': 'Long reply'}]})
        await asyncio.wait_for(speaking.wait(), 1)
        await asyncio.sleep(.01)
        assert len(source_chunks) < 10  # bounded read-ahead, despite 1000 ready chunks
        await asyncio.wait_for(engine.close(), 1)
        assert voice_closed.is_set() and model_closed.is_set()
        assert engine._gen.done()
        assert engine._queue.qsize() == 1 and engine._queue.get_nowait() is None

    asyncio.run(scenario())


def test_failed_speech_consumer_unblocks_the_model_producer():
    async def scenario():
        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                for index in range(100):
                    yield {'text': f'Complete sentence {index}. '}

        engine = PipelineEngine(Model(), tts=object())
        attempts = []

        async def failing_speech(text, *, language=None):
            attempts.append(text)
            if len(attempts) == 1:
                await asyncio.sleep(.01)  # allow producer to fill its lookahead
                raise RuntimeError('consumer failed')

        engine._speak = failing_speech
        engine._report = lambda *args: None
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'Reply'}]})
            await asyncio.wait_for(engine._gen, 1)
            assert len(attempts) == 2  # original sentence, then the failure notice
            events = []
            while not engine._queue.empty():
                events.append(engine._queue.get_nowait())
            assert events[-1].server_content.turn_complete
            assert not any(task.get_name() == 'pipeline-sentence-speech' and not task.done()
                           for task in asyncio.all_tasks())
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_followup_during_generation_keeps_request_reply_chronology():
    async def scenario():
        started, release, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                seen.append(messages)
                if len(seen) == 1:
                    started.set()
                    await release.wait()
                    yield {'text': 'First answer.'}
                else:
                    second_started.set()
                    yield {'text': 'Second answer.'}

        engine = PipelineEngine(Model())
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'First request'}]})
            await started.wait()
            await engine.send_client_content(turns={'parts': [{'text': 'Second request'}]})
            release.set()
            await asyncio.wait_for(second_started.wait(), 1)
            await engine._gen
            assert [(entry['role'], entry['content']) for entry in seen[-1]] == [
                ('user', 'First request'), ('assistant', 'First answer.'),
                ('user', 'Second request')]
            assert [(entry['role'], entry['content']) for entry in engine._history] == [
                ('user', 'First request'), ('assistant', 'First answer.'),
                ('user', 'Second request'), ('assistant', 'Second answer.')]
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_history_retains_complete_exchanges_and_current_tool_evidence():
    engine = PipelineEngine(object(), history_chars=360)
    old_question = {'role': 'user', 'content': 'Important constraint ' + 'x' * 180}
    old_answer = {'role': 'assistant', 'content': 'Old short answer.'}
    question = {'role': 'user', 'content': 'New request'}
    engine._history = [old_question, old_answer, question]
    # There is room for the old answer alone, but not its question. Neither
    # survives: retaining an answer without its constraints misleads the model.
    engine._history_chars = engine._history_cost(old_answer) + engine._history_cost(question)
    assert engine._messages() == [question]

    engine._history_chars = 700
    current = [question,
               {'role': 'assistant', 'content': None, 'tool_calls': [
                   {'id': 'call', 'type': 'function', 'function': {'name': 'inspect', 'arguments': '{}'}}]},
               {'role': 'tool', 'tool_call_id': 'call', 'name': 'inspect', 'content': 'Observed evidence'},
               {'role': 'user', 'content': 'Summarize that evidence'}]
    engine._history = [old_question, old_answer] + current
    assert engine._messages()[-4:] == current


def test_tool_call_is_delivered_after_acknowledgement_audio():
    async def scenario():
        speaking, release = asyncio.Event(), asyncio.Event()

        class Model:
            caps = {'tools': True, 'tool_format': 'openai'}

            async def chat(self, messages, tools=None):
                yield {'text': 'I will inspect that.'}
                yield {'tool_calls': [FunctionCall('id', 'inspect', {})]}

        class Voice:
            async def speak(self, text, **kwargs):
                speaking.set()
                await release.wait()
                yield b'acknowledgement audio\0'

        engine = PipelineEngine(Model(), tts=Voice())
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'Inspect the fixture'}]})
            await asyncio.wait_for(speaking.wait(), 1)
            first = engine._queue.get_nowait()
            assert first.server_content.output_transcription.text == 'I will inspect that.'
            assert engine._queue.empty() and not engine._awaiting
            release.set()
            await asyncio.wait_for(engine._gen, 1)
            assert engine._queue.get_nowait().data == b'acknowledgement audio\0'
            assert engine._queue.get_nowait().tool_call.function_calls[0].name == 'inspect'
            assert engine._queue.empty()  # tool turn stays open until results arrive
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_interruption_joins_old_voice_before_followup_speech():
    async def scenario():
        started, old_closed, new_spoken = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                seen.append(messages)
                yield {'text': 'Old answer.' if len(seen) == 1 else 'New answer.'}

        class Voice:
            async def speak(self, text, **kwargs):
                if text == 'Old answer.':
                    try:
                        started.set()
                        await asyncio.Event().wait()
                    finally:
                        await asyncio.sleep(0)
                        old_closed.set()
                else:
                    assert old_closed.is_set()
                    new_spoken.set()
                    yield b'new audio\0'

        engine = PipelineEngine(Model(), tts=Voice())
        try:
            await engine.send_client_content(turns={'parts': [{'text': 'Old question'}]})
            await asyncio.wait_for(started.wait(), 1)
            engine.interrupt()
            await engine.send_client_content(turns={'parts': [{'text': 'New question'}]})
            await asyncio.wait_for(new_spoken.wait(), 1)
            await engine._gen
            assert [(entry['role'], entry['content']) for entry in seen[-1]] == [
                ('user', 'Old question'), ('assistant', 'Old answer.'), ('user', 'New question')]
            audio = []
            while not engine._queue.empty():
                msg = engine._queue.get_nowait()
                if msg.data:
                    audio.append(msg.data)
            assert audio == [b'new audio\0']
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_queued_recognition_does_not_switch_the_voice_mid_reply():
    async def scenario():
        from types import SimpleNamespace

        entered = asyncio.Event()
        release = asyncio.Event()
        languages = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                yield {"text": "This is the first sentence. This is the second sentence."}

        class Voice:
            async def speak(self, text, *, language=None):
                languages.append(language)
                if len(languages) == 1:
                    entered.set()
                    await release.wait()
                yield b"\x00\x00" * 100

        recognizer = SimpleNamespace(detected_language="en")
        engine = PipelineEngine(Model(), stt=recognizer, tts=Voice())
        try:
            await engine.send_client_content(turns={"parts": [{"text": "Reply in two sentences"}]})
            await asyncio.wait_for(entered.wait(), 1)
            recognizer.detected_language = "fr"
            release.set()
            await asyncio.wait_for(engine._gen, 1)
            assert languages == ["en", "en"]
        finally:
            release.set()
            await engine.close()

    asyncio.run(scenario())
