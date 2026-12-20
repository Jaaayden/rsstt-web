from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from feedparser import FeedParserDict

from conftest import ORIGIN, token
from src.management import delivery_guard as guard, manual_fetch
from src.management.notifications import Notifications
from src.management.server import NOTIFICATIONS_KEY

HEAD = {'Origin': ORIGIN}


async def setup(ctx):
    engine = ctx.client.server.app[NOTIFICATIONS_KEY]
    await engine.close()
    await engine.configure({'policy': {'enabled': True, 'guard_enabled': True},
                            'channels': {'bark': {'enabled': True, 'url': 'https://example.invalid/test'}}})
    return engine


def posts(n):
    return [FeedParserDict(id=str(i), title=f'Old {i}', published='2001-01-01T12:34:00Z',
                           summary='private content') for i in range(n)]


async def test_window_restart_expiry_and_digest(logged):
    e = await setup(logged)
    now = datetime.now(timezone.utc)
    batch = posts(15)
    for minutes in (0, 10):
        assert await e.protect(1, batch, now + timedelta(minutes=minutes)) == (batch, [])
    e = await Notifications(logged.store, offline=True).open()
    trigger = now + timedelta(minutes=20)
    assert await e.protect(1, batch, trigger) == ([], batch)
    assert len(await e.history()) == 1
    fresh = [{'published': now.isoformat()}]
    assert await e.protect(1, batch[:1] + fresh, trigger + timedelta(minutes=1)) == (fresh, batch[:1])
    await e.protect(2, posts(21), trigger + timedelta(minutes=2))
    digest, first = await e.history()
    assert first['event'] == 'delivery.guarded' and first['subject'].endswith(':window')
    assert digest['event'] == 'delivery.digest' and digest['due'] == trigger.timestamp() + 900
    title, body = await e.compose(digest)
    assert '37' in title and '16' in body and '21' in body and 'private' not in body
    assert (await guard.rules(e, 1))['until'] == trigger.timestamp() + 6*3600
    assert await e.protect(1, batch, trigger + timedelta(hours=6)) == (batch, [])
    assert await e.protect(1, batch, trigger + timedelta(hours=7)) == (batch, [])
    assert await e.protect(1, batch, trigger + timedelta(hours=7, minutes=1)) == (batch, [])
    assert await e.protect(1, batch, trigger + timedelta(hours=7, minutes=2)) == ([], batch)
    assert len(await e.history()) == 3


async def test_feed_overrides_and_release(logged):
    e = await setup(logged)
    now = datetime.now(timezone.utc)
    path = f'/api/guard/feeds/{logged.feed.id}'
    async def patch(**kw):
        return await logged.client.patch(path, json=kw, headers=HEAD)
    assert (await patch(mode='custom', guard_hours=False)).status == 400
    assert (await patch(mode='custom', guard_limit=2)).status == 200
    assert await e.protect(logged.feed.id, posts(3), now) == ([], posts(3))
    assert (await (await logged.client.get('/api/guard')).json())['active']
    assert (await (await patch(action='release')).json())['until'] == 0
    assert await e.protect(logged.feed.id, posts(1), now) == (posts(1), [])
    assert (await patch(mode='off')).status == 200
    assert await e.protect(logged.feed.id, posts(40), now) == (posts(40), [])
    assert (await (await patch(mode='inherit')).json())['values']['guard_limit'] == 20
    assert (await logged.client.get('/api/guard', headers=await token(logged))).status == 403


async def test_review_original_target_and_expiration(logged, monkeypatch):
    e = await setup(logged)
    now = datetime.now(timezone.utc)
    await e.protect(logged.feed.id, posts(21), now, [logged.sub, logged.other])
    batch = (await (await logged.client.get('/api/guard')).json())['items'][0]
    path = f"/api/guard/runs/{batch['id']}"
    async def detail():
        return (await (await logged.client.get(path)).json())['items']
    rows = await detail()
    assert len(rows) == 42 and 'private content' not in str(rows)
    post = rows[0]['id']
    async def action(kind, **kw):
        return await logged.client.post(path, json=dict(action=kind, sub=logged.sub.id, **kw), headers=HEAD)
    assert (await action('replay', post=post)).status == 400
    send = AsyncMock(return_value=True)
    parse = AsyncMock(return_value=SimpleNamespace(send_formatted_post_according_to_sub=send))
    monkeypatch.setattr(manual_fetch, 'get_post_from_entry', parse)
    await type(logged.sub).filter(id=logged.sub.id).update(state=0)
    assert (await action('replay', post=post, confirm=True)).status == 409
    await type(logged.sub).filter(id=logged.sub.id).update(state=1)
    assert (await action('replay', post=post, confirm=True)).status == 200
    assert (await action('replay', post=post, confirm=True)).status == 409
    assert parse.await_args.args[0].summary == 'private content'
    assert send.await_count == 1 and send.await_args.args[0].user_id == logged.sub.user_id
    send.return_value = False
    assert (await action('replay', post=rows[1]['id'], confirm=True)).status == 400
    assert (await action('ignore', confirm=True)).status == 200
    rows = await detail()
    assert [r['status'] for r in rows] == ['sent','unconfirmed'] + ['ignored']*19 + ['pending']*21
    await guard.cleanup(logged.store, now.timestamp()+guard.RETENTION)
    for table in ('guard_runs','guard_posts','guard_review'):
        assert not await logged.store.rows('SELECT * FROM '+table)


async def test_queue_failure_preserves_review_and_blocks_only_old(logged, monkeypatch):
    engine = await setup(logged)
    monkeypatch.setattr(engine, 'enqueue', AsyncMock(side_effect=RuntimeError()))
    fresh = [{'title': 'Undated'}]
    old = posts(21)
    assert await engine.protect(logged.feed.id, old+fresh, datetime.now(timezone.utc), [logged.sub]) == (fresh, old)
    assert engine.degraded and not await engine.history()
    assert len(await logged.store.rows('SELECT post FROM guard_review')) == 21
