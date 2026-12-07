import asyncio
from datetime import datetime
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from feedparser import FeedParserDict
from telethon.errors import RpcCallFailError

from src import db, env, locks
from src.management import articles, diagnostics, metrics
from src.monitor import _retry_queue
from src.monitor._notifier import Notifier
from src.monitor._retry_queue import PendingDelivery, delivery_retry_queue
from src.parsing.message import Message, MessageDispatcher

notifier_module = importlib.import_module('src.monitor._notifier')


@pytest.fixture(autouse=True)
async def isolated_retry_queue(monkeypatch):
    delivery_retry_queue.reset()
    monkeypatch.setattr(delivery_retry_queue, 'backoff', (0.01, 0.01, 0.01, 0.01, 0.01))
    monkeypatch.setattr(delivery_retry_queue, 'jitter', 0.0)
    monkeypatch.setattr(delivery_retry_queue, 'max_per_target', _retry_queue.MAX_PER_TARGET)
    monkeypatch.setattr(delivery_retry_queue, 'max_total', _retry_queue.MAX_TOTAL)
    monkeypatch.setattr(Message, 'server_error_backoff', ())
    monkeypatch.setattr(locks, 'user_msg_locks', lambda ident: (asyncio.Lock(), asyncio.Lock()))
    monkeypatch.setattr(Notifier, '_user_blocked_counter', Notifier._user_blocked_counter.__class__())
    yield
    await delivery_retry_queue.close()
    delivery_retry_queue.reset()


@pytest.fixture
def events(monkeypatch):
    captured = []

    def emit(category, level, code, message, **values):
        captured.append(dict(category=category, level=level, code=code, message=message, **values))
        return True

    async def record(*args, **kwargs):
        return emit(*args, **kwargs)

    monkeypatch.setattr(diagnostics, 'emit', emit)
    monkeypatch.setattr(diagnostics, 'record', record)
    return captured


def make_entry(idx=1):
    return FeedParserDict(
        guid=f'article-{idx}',
        title=f'Article {idx}',
        summary=f'<p>Body {idx}</p>',
        link=f'https://example.invalid/{idx}',
    )


def mock_error_notice(monkeypatch):
    notices = []

    class FakeErrorPost:
        def __init__(self, html, **kwargs):
            self.html = html
            self.kwargs = kwargs

        async def send_formatted_post(self, chat_id, send_mode=2):
            notices.append((chat_id, send_mode, self.html))
            return True

    monkeypatch.setattr(notifier_module, 'Post', FakeErrorPost)
    return notices


async def wait_until(predicate, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError('Timed out waiting for delayed retry queue condition')
        await asyncio.sleep(0.005)


async def test_long_outage_recovers_via_delayed_queue(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    notices = mock_error_notice(monkeypatch)
    delivered_count = 0

    async def record_metric(**kwargs):
        nonlocal delivered_count
        delivered_count += kwargs.get('delivered', 0)

    monkeypatch.setattr(metrics, 'record', record_metric)
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)

    attempts = 0

    async def send(sub):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise RpcCallFailError(None)
        return True

    post = SimpleNamespace(
        send_formatted_post_according_to_sub=send,
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))

    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)

    queued_row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert queued_row['status'] == 'queued'
    assert notices == []
    assert delivery_retry_queue.has_pending(context.sub.user_id)

    await wait_until(lambda: not delivery_retry_queue.has_pending(context.sub.user_id))

    sent_row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert sent_row['status'] == 'sent'
    assert sent_row['last_sent_at']
    assert attempts == 3
    assert delivered_count == 1
    assert notices == []
    assert any(item['code'] == 'delivery.recovered' for item in events)
    assert all(isinstance(item['context']['next_retry_at'], datetime)
               for item in events if item['code'] == 'delivery.transport_retry')


async def test_same_target_entries_queue_fifo_and_flush_in_order(context, monkeypatch, events):
    e1, e2 = make_entry(1), make_entry(2)
    await context.store.articles.capture(context.feed.id, [e1, e2])
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)
    monkeypatch.setattr(metrics, 'record', AsyncMock())

    sent_order = []
    fail_first_for_e1 = True

    def make_post(entry, is_first):
        async def send(sub):
            nonlocal fail_first_for_e1
            if is_first and fail_first_for_e1:
                fail_first_for_e1 = False
                raise RpcCallFailError(None)
            sent_order.append(entry['link'])
            return True

        return SimpleNamespace(
            send_formatted_post_according_to_sub=send,
            link=entry['link'],
            feed_link=context.feed.link,
            title=entry['title'],
            feed_title=context.feed.title,
            author=None,
        )

    posts = [make_post(e1, True), make_post(e2, False)]
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(side_effect=posts))

    notifier = Notifier(context.feed, [context.sub], entries=[e1, e2], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)
    assert delivery_retry_queue.pending_count(context.sub.user_id) == 1

    await notifier._notify_sub_with_entry_idx(1, context.sub)
    assert delivery_retry_queue.pending_count(context.sub.user_id) == 2
    assert sent_order == []  # second post queued without hitting Telegram during outage

    await wait_until(lambda: not delivery_retry_queue.has_pending(context.sub.user_id))
    assert sent_order == [e1['link'], e2['link']]


async def test_delayed_retries_exhausted_reports_error_once(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    notices = mock_error_notice(monkeypatch)
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)

    send = AsyncMock(side_effect=RpcCallFailError(None))
    post = SimpleNamespace(
        send_formatted_post_according_to_sub=send,
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))

    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)
    await wait_until(lambda: not delivery_retry_queue.has_pending(context.sub.user_id))

    assert send.await_count == 1 + len(delivery_retry_queue.backoff)
    assert len(notices) == 1
    row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert row['status'] == 'failed' and row['detail'] == 'RpcCallFailError'
    assert events[-2]['code'] == 'delivery.transport_failed'
    assert events[-1]['code'] == 'delivery.failed'


async def test_paused_subscription_stops_delayed_retry_before_send(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)
    monkeypatch.setattr(delivery_retry_queue, 'backoff', (0.04, 0.04))

    send = AsyncMock(side_effect=RpcCallFailError(None))
    post = SimpleNamespace(
        send_formatted_post_according_to_sub=send,
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))

    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)
    assert send.await_count == 1

    await db.Sub.filter(id=context.sub.id).update(state=0)
    await wait_until(lambda: not delivery_retry_queue.has_pending(context.sub.user_id))

    assert send.await_count == 1
    row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert row['status'] == 'failed'
    assert events[-1]['code'] == 'delivery.stopped'


async def test_partial_multipart_post_resumes_only_second_chunk_from_queue(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    monkeypatch.setattr(metrics, 'record', AsyncMock())

    chunk1 = SimpleNamespace(id=11)
    chunk2 = SimpleNamespace(id=12)
    sent_calls = []

    async def send_message(**kwargs):
        sent_calls.append((kwargs['message'], kwargs['reply_to']))
        if len(sent_calls) == 2:
            raise RpcCallFailError(None)
        return chunk1 if kwargs['message'] == 'chunk-1' else chunk2

    monkeypatch.setattr(
        env,
        'bot',
        SimpleNamespace(get_input_entity=AsyncMock(return_value=object()), send_message=send_message),
        raising=False,
    )

    dispatcher = MessageDispatcher(context.sub.user_id, html='placeholder')
    dispatcher.messages = [
        Message(context.sub.user_id, plain_text='chunk-1'),
        Message(context.sub.user_id, plain_text='chunk-2'),
    ]

    post = SimpleNamespace(
        send_formatted_post_according_to_sub=lambda sub: dispatcher.send_messages(),
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))

    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)
    await wait_until(lambda: not delivery_retry_queue.has_pending(context.sub.user_id))

    assert sent_calls == [('chunk-1', None), ('chunk-2', chunk1), ('chunk-2', chunk1)]
    row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert row['status'] == 'sent'


async def test_queue_limit_rejects_overflow_and_reports_failure(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    notices = mock_error_notice(monkeypatch)
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)
    monkeypatch.setattr(delivery_retry_queue, 'max_per_target', 1)
    monkeypatch.setattr(delivery_retry_queue, 'backoff', (5.0,))

    send = AsyncMock(side_effect=RpcCallFailError(None))
    post = SimpleNamespace(
        send_formatted_post_according_to_sub=send,
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    assert delivery_retry_queue.enqueue(PendingDelivery(
        feed=context.feed,
        sub=context.sub,
        post=post,
        entry=entry,
        article_journal=None,
        article_source='scheduled',
        resolve_subscription=None,
        on_blocked=AsyncMock(),
    )) is not None

    # Second article finds has_pending(user_id)=True, enqueue refuses at cap=1, falls back to send and fails.
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))
    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)

    assert delivery_retry_queue.pending_count(context.sub.user_id) == 1
    assert len(notices) == 1
    row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert row['status'] == 'failed'
    assert events[-1]['code'] == 'delivery.failed'


async def test_close_cancels_workers_and_marks_pending_failed(context, monkeypatch, events):
    entry = make_entry(1)
    await context.store.articles.capture(context.feed.id, [entry])
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object())), raising=False)
    monkeypatch.setattr(delivery_retry_queue, 'backoff', (30.0,))

    send = AsyncMock(side_effect=RpcCallFailError(None))
    post = SimpleNamespace(
        send_formatted_post_according_to_sub=send,
        link=entry['link'],
        feed_link=context.feed.link,
        title=entry['title'],
        feed_title=context.feed.title,
        author=None,
    )
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))

    notifier = Notifier(context.feed, [context.sub], entries=[entry], article_journal=context.store.articles)
    await notifier._notify_sub_with_entry_idx(0, context.sub)
    assert delivery_retry_queue.pending_count(context.sub.user_id) == 1

    await delivery_retry_queue.close()
    assert delivery_retry_queue.pending_count() == 0

    row = (await context.store.articles.history(context.feed.id, context.sub.user_id))['items'][0]
    assert row['status'] == 'failed' and '实例停止' in row['detail']

    assert delivery_retry_queue.enqueue(PendingDelivery(
        feed=context.feed,
        sub=context.sub,
        post=post,
        entry=entry,
        article_journal=None,
        article_source='scheduled',
        resolve_subscription=None,
        on_blocked=AsyncMock(),
    )) is None
