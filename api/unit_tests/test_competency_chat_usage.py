from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, call

import pytest

from utilities.llm.llm_agent import llm_openai_agent as chat


def _agent():
    agent = object.__new__(chat.LLMOpenAIAgent)
    agent.client = Mock()
    agent.thread = SimpleNamespace(id='private-thread')
    agent.assistant = SimpleNamespace(id='private-assistant', model='gpt-4o')
    agent.conversation = []
    agent.db = Mock()
    agent.logger = Mock()
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize(('status', 'refused', 'expected'), [
    ('completed', False, 'succeeded'),
    ('completed', True, 'refused'),
    ('failed', False, 'failed'),
    ('incomplete', False, 'failed'),
])
async def test_counts_stream_once_with_reported_usage(monkeypatch, status, refused, expected):
    agent = _agent()
    recorder_factory = Mock()
    monkeypatch.setattr(chat, 'AiUsage', recorder_factory)
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    run = SimpleNamespace(status=status, model='gpt-4o-snapshot', usage=usage)
    monkeypatch.setattr(chat.LLMOpenAIAgent.EventHandler, 'current_run', PropertyMock(return_value=run))

    def open_stream(*, event_handler, **kwargs):
        stream = MagicMock()

        def receive_events():
            if refused:
                event_handler.on_message_done(SimpleNamespace(
                    role='assistant', content=[SimpleNamespace(type='refusal')],
                ))
            else:
                event_handler.current_response = ['Example', ' reply']

        stream.__enter__.return_value.until_done.side_effect = receive_events
        return stream

    agent.client.beta.threads.runs.stream.side_effect = open_stream
    websocket = AsyncMock()

    await agent.stream_response(websocket)

    recorder_factory.assert_called_once_with(agent.db)
    recorder_factory.return_value.record_provider_call.assert_called_once_with(
        feature='competency_chat', model='gpt-4o-snapshot', outcome=expected, usage=usage,
    )
    if not refused:
        assert websocket.send_text.await_args_list == [call('Example'), call(' reply'), call('Example reply')]
        assert agent.conversation == [('Assistant', 'Example reply')]


@pytest.mark.asyncio
async def test_count_failed_request_when_no_run_was_reported(monkeypatch):
    agent = _agent()
    recorder_factory = Mock()
    monkeypatch.setattr(chat, 'AiUsage', recorder_factory)
    agent.client.beta.threads.runs.stream.side_effect = RuntimeError('stream unavailable')

    await agent.stream_response(AsyncMock())

    recorder_factory.return_value.record_provider_call.assert_called_once_with(
        feature='competency_chat', model='gpt-4o', outcome='failed', usage=None,
    )


@pytest.mark.asyncio
async def test_missing_local_thread_does_not_count_as_a_request(monkeypatch):
    agent = _agent()
    del agent.thread
    recorder_factory = Mock()
    monkeypatch.setattr(chat, 'AiUsage', recorder_factory)

    await agent.stream_response(AsyncMock())

    agent.client.beta.threads.runs.stream.assert_not_called()
    recorder_factory.assert_not_called()
