import asyncio
from datetime import datetime
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.errors import RpcCallFailError
from telethon.tl import functions, types

if 'src.env' not in sys.modules:
    _CONFIG = tempfile.TemporaryDirectory(prefix='rsstt-parsing-tests-')
    os.environ.update(TOKEN='test', MANAGER='1', MULTIPROCESSING='0')
    _argv = sys.argv
    sys.argv = [sys.argv[0], '-c', _CONFIG.name]
    import src.env  # noqa: F401,E402
    sys.argv = _argv

from src import env, locks  # noqa: E402
from src.management import diagnostics, send_guard  # noqa: E402
from src.parsing.medium import MEDIA_GROUP  # noqa: E402
from src.parsing.message import Message  # noqa: E402


@pytest.fixture
def retry_env(monkeypatch):
    events = []
    sleeps = []
    msg_lock = asyncio.Lock()
    flood_lock = asyncio.Lock()

    def emit(category, level, code, message, **values):
        events.append(dict(category=category, level=level, code=code, message=message, **values))
        return True

    async def fake_sleep(delay):
        assert not msg_lock.locked()
        sleeps.append(delay)

    monkeypatch.setattr(diagnostics, 'emit', emit)
    monkeypatch.setattr(locks, 'user_msg_locks', lambda ident: (msg_lock, flood_lock))
    monkeypatch.setattr(asyncio, 'sleep', fake_sleep)
    return SimpleNamespace(events=events, sleeps=sleeps, msg_lock=msg_lock)


async def test_server_error_backoff_retries_then_succeeds(monkeypatch, retry_env):
    err = RpcCallFailError(None)
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=[err, err, err, 'ok']))
    monkeypatch.setattr(env, 'bot', bot, raising=False)

    message = Message(123, plain_text='hello')
    assert await message.send() == 'ok'
    assert bot.send_message.await_count == 4
    assert message.server_error_tries == 3
    assert len(retry_env.sleeps) == 3

    for delay, base in zip(retry_env.sleeps, Message.server_error_backoff[:3]):
        low = base * (1.0 - Message.server_error_jitter)
        high = base * (1.0 + Message.server_error_jitter)
        assert low <= delay <= high

    assert [item['code'] for item in retry_env.events] == ['delivery.transport_retry'] * 3
    for item in retry_env.events:
        assert item['context']['status'] == 'pending'
        assert isinstance(item['context']['next_retry_at'], datetime)
        sanitized = diagnostics._context(item['context'])
        assert 'next_retry_at' in sanitized


async def test_server_error_exhausted_raises_and_records_failed(monkeypatch, retry_env):
    err = RpcCallFailError(None)
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=err))
    monkeypatch.setattr(env, 'bot', bot, raising=False)

    message = Message(123, plain_text='hello')
    with pytest.raises(RpcCallFailError):
        await message.send()

    expected_retries = len(Message.server_error_backoff)
    assert bot.send_message.await_count == expected_retries + 1
    assert len(retry_env.sleeps) == expected_retries
    for delay, base in zip(retry_env.sleeps, Message.server_error_backoff):
        low = base * (1.0 - Message.server_error_jitter)
        high = base * (1.0 + Message.server_error_jitter)
        assert low <= delay <= high

    assert [item['code'] for item in retry_env.events] == (
        ['delivery.transport_retry'] * expected_retries + ['delivery.transport_failed']
    )
    assert retry_env.events[-1]['context']['status'] == 'failed'
    assert 'next_retry_at' not in retry_env.events[-1]['context']


async def test_media_group_reuses_random_id_across_server_error_retries(monkeypatch, retry_env):
    captured_random_ids = []

    class FakeBot:
        async def _file_to_media(self, medium):
            return None, types.InputMediaEmpty(), None

        async def get_input_entity(self, user_id):
            return types.InputPeerChannel(channel_id=123, access_hash=456)

        async def __call__(self, request):
            assert isinstance(request, functions.messages.SendMultiMediaRequest)
            captured_random_ids.append([item.random_id for item in request.multi_media])
            if len(captured_random_ids) == 1:
                raise RpcCallFailError(None)
            return 'updates'

        def _get_response_message(self, random_ids, result, entity):
            return ['msg1', 'msg2']

    monkeypatch.setattr(env, 'bot', FakeBot(), raising=False)
    message = Message(123, plain_text='album', media=[object(), object()], media_type=MEDIA_GROUP)
    assert await message.send() == ['msg1', 'msg2']
    assert len(captured_random_ids) == 2
    assert len(captured_random_ids[0]) == 2
    assert captured_random_ids[0] == captured_random_ids[1]
    assert len(retry_env.sleeps) == 1


async def test_server_error_cancelled_during_backoff_propagates(monkeypatch, retry_env):
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RpcCallFailError(None)))
    monkeypatch.setattr(env, 'bot', bot, raising=False)

    async def cancel_sleep(_delay):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, 'sleep', cancel_sleep)

    message = Message(123, plain_text='hello')
    with pytest.raises(asyncio.CancelledError):
        await message.send()

    assert bot.send_message.await_count == 1
    assert [item['code'] for item in retry_env.events] == ['delivery.transport_retry']


async def test_server_error_stops_when_send_guard_revoked(monkeypatch, retry_env):
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RpcCallFailError(None)))
    monkeypatch.setattr(env, 'bot', bot, raising=False)

    checks = 0

    async def resolve():
        nonlocal checks
        checks += 1
        return object() if checks == 1 else None

    message = Message(123, plain_text='hello')
    with send_guard.enforce(resolve, 123):
        with pytest.raises(send_guard.SendStopped):
            await message.send()

    assert bot.send_message.await_count == 1
    assert len(retry_env.sleeps) == 1
