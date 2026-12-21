import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from feedparser import FeedParserDict

from src import db, env, locks, web
from src.command import inner
from src.management import manual_fetch
from src.monitor._monitor import Monitor
from src.monitor._notifier import Notifier
from src.parsing.message import Message
from test_manual_fetch import completed, finished_batch, response
from conftest import ORIGIN


@pytest.fixture(autouse=True)
def isolated_monitor(monkeypatch):
    monkeypatch.setattr(Monitor, '_singleton', None)


async def agent(ctx, *capabilities, targets=None, feeds=None):
    ident, secret = await ctx.store.issue('Fetch integration', 'token', capabilities=list(capabilities),
                                           targets=targets, feeds=feeds)
    return ident, {'Authorization': f'Bearer {secret}'}


def entry():
    return FeedParserDict(guid='new-entry', title='One', link='https://example.invalid/one')


def request_fetch(ctx, headers, mode='updates', sub=None):
    return ctx.client.post(f'/api/subscriptions/{(sub or ctx.sub).id}/fetch-now', headers=headers,
                           json={'mode': mode, 'confirm': True})


async def test_updates_requires_the_whole_shared_feed_even_for_paused_recipients(context, monkeypatch):
    await db.Sub.filter(id=context.other.id).update(state=0)
    fetch = AsyncMock(return_value=response(context.feed, [entry()]))
    monkeypatch.setattr(web, 'feed_get', fetch)
    _, headers = await agent(context, 'fetch:run', targets=[str(context.sub.user_id)], feeds=[context.feed.id])
    path = f'/api/subscriptions/{context.sub.id}/fetch-now'
    details = await (await context.client.get(path, headers=headers)).json()
    assert not details['available'] and details['modes'] == [] and details['affected_recipients'] == 0
    rejected = await request_fetch(context, headers)
    assert rejected.status == 403 and (await rejected.json())['code'] == 'SCOPE_DENIED'
    batch = await context.client.post('/api/subscriptions/fetch-now/batch', headers=headers,
                                      json={'ids': [context.sub.id], 'confirm': True})
    assert batch.status == 403 and (await batch.json())['code'] == 'SCOPE_DENIED'
    denied = await request_fetch(context, headers, 'test_latest')
    assert denied.status == 403 and (await denied.json())['required_permission'] == 'delivery:test'
    fetch.assert_not_awaited()


async def test_test_latest_is_scoped_to_one_chat_and_requires_its_own_capability(logged, monkeypatch):
    _, headers = await agent(logged, 'delivery:test', targets=[str(logged.sub.user_id)], feeds=[logged.feed.id])
    monkeypatch.setattr(web, 'feed_get', AsyncMock(return_value=response(logged.feed, [entry()])))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(manual_fetch, 'get_post_from_entry', AsyncMock(return_value=SimpleNamespace(
        send_formatted_post_according_to_sub=send)))
    details = await (await logged.client.get(f'/api/subscriptions/{logged.sub.id}/fetch-now', headers=headers)).json()
    assert details['available'] and details['modes'] == ['test_latest'] and details['affected_recipients'] == 1
    denied = await request_fetch(logged, headers)
    assert denied.status == 403 and (await denied.json())['required_permission'] == 'fetch:run'
    assert (await request_fetch(logged, headers, 'test_latest', logged.other)).status == 404
    accepted = await request_fetch(logged, headers, 'test_latest')
    assert accepted.status == 202
    job = await completed(logged, await accepted.json())
    assert job['status'] == 'completed' and job['result']['affected_recipients'] == 1
    send.assert_awaited_once()
    assert send.await_args.args[0].user_id == logged.sub.user_id
    assert (await logged.client.get('/api/fetch-jobs/' + job['id'], headers=headers)).status == 200


async def test_job_status_and_deduplication_do_not_cross_tokens(logged, monkeypatch):
    ident, headers = await agent(logged, 'fetch:run', feeds=[logged.feed.id])
    _, other = await agent(logged, 'fetch:run', feeds=[logged.feed.id])
    started, release = asyncio.Event(), asyncio.Event()

    async def fetching(*args, **kwargs):
        started.set()
        await release.wait()
        return response(logged.feed, [entry()])

    fetch = AsyncMock(side_effect=fetching)
    monkeypatch.setattr(web, 'feed_get', fetch)
    monkeypatch.setattr(Notifier, 'notify_all', AsyncMock())
    first = await request_fetch(logged, headers)
    assert first.status == 202
    job = await first.json()
    path = '/api/fetch-jobs/' + job['id']
    try:
        await asyncio.wait_for(started.wait(), 1)
        again = await request_fetch(logged, headers)
        assert again.status == 202 and (await again.json())['id'] == job['id']
        assert (await request_fetch(logged, other)).status == 409
        assert (await logged.client.get(path, headers=other)).status == 404
        assert (await logged.client.get(path, headers=headers)).status == 200
    finally:
        release.set()
    assert (await completed(logged, job))['status'] == 'completed'
    fetch.assert_awaited_once()
    change = await logged.client.patch('/api/tokens/' + ident, json={'capabilities': ['delivery:test']},
                                       headers={'Origin': ORIGIN})
    assert change.status == 200
    denied = await logged.client.get(path, headers=headers)
    assert denied.status == 403 and (await denied.json())['required_permission'] == 'fetch:run'


async def test_batch_authorizes_all_feeds_before_start_and_is_owned_by_one_token(logged, monkeypatch):
    _, limited = await agent(logged, 'fetch:run', targets=[str(logged.sub.user_id)])
    ident, headers = await agent(logged, 'fetch:run')
    _, other = await agent(logged, 'fetch:run')
    feed = await db.Feed.create(title='Second', link='https://example.invalid/feed-2')
    sub = await db.Sub.create(feed=feed, user_id=logged.sub.user_id)
    fetch = AsyncMock(side_effect=lambda url, **kwargs: response(feed if url == feed.link else logged.feed, [entry()]))
    monkeypatch.setattr(web, 'feed_get', fetch)
    monkeypatch.setattr(Notifier, 'notify_all', AsyncMock())
    body = {'ids': [sub.id, logged.sub.id], 'confirm': True}
    path = '/api/subscriptions/fetch-now/batch'
    rejected = await logged.client.post(path, headers=limited, json=body)
    assert rejected.status == 403 and (await rejected.json())['code'] == 'SCOPE_DENIED'
    fetch.assert_not_awaited()
    accepted = await logged.client.post(path, headers=headers, json=body)
    assert accepted.status == 202
    result = await finished_batch(logged, await accepted.json())
    assert result['counts']['completed'] == 2
    status_url = '/api/fetch-batches/' + result['id']
    assert (await logged.client.get(status_url, headers=other)).status == 404
    assert (await logged.client.get(status_url, headers=headers)).status == 200
    change = await logged.client.patch('/api/tokens/' + ident, json={'feeds': [feed.id]}, headers={'Origin': ORIGIN})
    assert change.status == 200
    denied = await logged.client.get(status_url, headers=headers)
    assert denied.status == 403 and (await denied.json())['code'] == 'SCOPE_DENIED'


@pytest.mark.parametrize('mode', ['updates', 'test_latest'])
async def test_disabling_token_after_http_prevents_persisting_result_or_sending(logged, monkeypatch, mode):
    capability = 'fetch:run' if mode == 'updates' else 'delivery:test'
    ident, headers = await agent(logged, capability, feeds=[logged.feed.id])
    logged.feed.entry_hashes = ['saved-baseline']
    await logged.feed.save()

    async def fetching(*args, **kwargs):
        await logged.store.execute('UPDATE token_meta SET enabled=0 WHERE id=?', (ident,))
        return response(logged.feed, [entry()])

    monkeypatch.setattr(web, 'feed_get', fetching)
    notify = AsyncMock()
    parse = AsyncMock()
    monkeypatch.setattr(Notifier, 'notify_all', notify)
    monkeypatch.setattr(manual_fetch, 'get_post_from_entry', parse)
    accepted = await request_fetch(logged, headers, mode)
    assert accepted.status == 202
    job = await completed(logged, await accepted.json())
    assert job['status'] == 'failed' and job['code'] == 'UNAUTHENTICATED'
    await logged.feed.refresh_from_db()
    assert logged.feed.entry_hashes == ['saved-baseline'] and logged.feed.etag is None
    assert not (await logged.store.articles.history(logged.feed.id, logged.sub.user_id))['items']
    notify.assert_not_awaited()
    parse.assert_not_awaited()


async def test_new_out_of_scope_recipient_during_http_stops_updates_before_mutation(logged, monkeypatch):
    await logged.other.delete()
    _, headers = await agent(logged, 'fetch:run', targets=[str(logged.sub.user_id)], feeds=[logged.feed.id])

    async def fetching(*args, **kwargs):
        await db.Sub.create(feed=logged.feed, user_id=logged.other.user_id)
        return response(logged.feed, [entry()])

    monkeypatch.setattr(web, 'feed_get', fetching)
    notify = AsyncMock()
    monkeypatch.setattr(Notifier, 'notify_all', notify)
    accepted = await request_fetch(logged, headers)
    assert accepted.status == 202
    job = await completed(logged, await accepted.json())
    assert job['status'] == 'failed' and job['code'] == 'SCOPE_DENIED'
    await logged.feed.refresh_from_db()
    assert not logged.feed.entry_hashes
    assert not (await logged.store.articles.history(logged.feed.id, logged.sub.user_id))['items']
    notify.assert_not_awaited()


async def test_redirect_cannot_merge_into_an_ungranted_feed(logged, monkeypatch):
    _, headers = await agent(logged, 'fetch:run', feeds=[logged.feed.id])
    redirect = await db.Feed.create(title='Outside', link='https://example.invalid/redirect')
    await db.Sub.create(feed=redirect, user_id=2)
    fetched = response(logged.feed, [entry()])
    fetched.url = redirect.link
    monkeypatch.setattr(web, 'feed_get', AsyncMock(return_value=fetched))
    notify = AsyncMock()
    monkeypatch.setattr(Notifier, 'notify_all', notify)
    accepted = await request_fetch(logged, headers)
    assert accepted.status == 202
    job = await completed(logged, await accepted.json())
    assert job['status'] == 'failed' and job['code'] == 'SCOPE_DENIED'
    await logged.feed.refresh_from_db()
    await redirect.refresh_from_db()
    assert not logged.feed.entry_hashes and not redirect.entry_hashes and redirect.title == 'Outside'
    assert await db.Sub.filter(feed=logged.feed).count() == 2
    assert await db.Sub.filter(feed=redirect).count() == 1
    notify.assert_not_awaited()


@pytest.mark.parametrize('revoke_before_warning', [False, True])
async def test_failure_deactivation_warning_rechecks_token(logged, monkeypatch, revoke_before_warning):
    ident, headers = await agent(logged, 'fetch:run', feeds=[logged.feed.id])
    logged.feed.error_count = 99
    await logged.feed.save()
    monkeypatch.setattr(web, 'feed_get', AsyncMock(return_value=SimpleNamespace(
        status=500, url=logged.feed.link, rss_d=None, error='network error')))
    send = AsyncMock(return_value=object())
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object()), send_message=send))
    deactivate = inner.utils.deactivate_feed

    async def deactivating(feed):
        result = await deactivate(feed)
        if revoke_before_warning:
            await logged.store.execute('DELETE FROM credentials WHERE id=?', (ident,))
        return result

    monkeypatch.setattr(inner.utils, 'deactivate_feed', deactivating)
    accepted = await request_fetch(logged, headers)
    assert accepted.status == 202
    job = await completed(logged, await accepted.json())
    assert job['status'] == 'failed' and job['code'] == 'MANUAL_FETCH_FAILED'
    await logged.feed.refresh_from_db()
    assert logged.feed.state == 0 and not await db.Sub.filter(feed=logged.feed, state=1).exists()
    expected = set() if revoke_before_warning else {logged.sub.user_id, logged.other.user_id}
    assert {call.args[0] for call in send.await_args_list} == expected


@pytest.mark.parametrize('mode', ['updates', 'test_latest'])
async def test_token_revoked_between_message_chunks_stops_remaining_rpc(logged, monkeypatch, mode):
    capability = 'fetch:run' if mode == 'updates' else 'delivery:test'
    ident, headers = await agent(logged, capability, feeds=[logged.feed.id])
    await db.Sub.filter(id=logged.other.id).update(state=0)
    monkeypatch.setattr(web, 'feed_get', AsyncMock(return_value=response(logged.feed, [entry()])))
    monkeypatch.setattr(locks, 'user_msg_locks', lambda _: (asyncio.Lock(), asyncio.Lock()))

    async def send_first(*args, **kwargs):
        await logged.store.execute('DELETE FROM credentials WHERE id=?', (ident,))
        return object()

    send = AsyncMock(side_effect=send_first)
    monkeypatch.setattr(env, 'bot', SimpleNamespace(get_input_entity=AsyncMock(return_value=object()), send_message=send))

    async def multipart(sub):
        await Message(sub.user_id, plain_text='first').send()
        await Message(sub.user_id, plain_text='second').send()
        return True

    post = SimpleNamespace(send_formatted_post_according_to_sub=multipart,
                           link='https://example.invalid/one', feed_link=logged.feed.link,
                           title='One', feed_title='Example', author=None)
    notifier_module = importlib.import_module('src.monitor._notifier')
    monkeypatch.setattr(notifier_module, 'get_post_from_entry', AsyncMock(return_value=post))
    monkeypatch.setattr(manual_fetch, 'get_post_from_entry', AsyncMock(return_value=post))

    async def immediate(self):
        await self._notify_all()

    monkeypatch.setattr(Notifier, 'notify_all', immediate)
    accepted = await request_fetch(logged, headers, mode)
    assert accepted.status == 202
    await completed(logged, await accepted.json())
    send.assert_awaited_once()
    row = (await logged.store.articles.history(logged.feed.id, logged.sub.user_id))['items'][0]
    assert row['status'] == 'unconfirmed' and '可能已有部分消息送达' in row['detail']
