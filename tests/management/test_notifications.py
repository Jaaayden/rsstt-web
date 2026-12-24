import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.management.notifications import Notifications
from src.management.store import Store
from conftest import ORIGIN, token

REAL_SEND = Notifications.send


@pytest.fixture(autouse=True)
def forbid_real_notifications(monkeypatch):
    async def forbidden(*args):
        raise AssertionError('Real notification transport forbidden')
    monkeypatch.setattr(Notifications, 'send', forbidden)


async def configured(store, offline=False, sender=None):
    engine = await Notifications(store, offline=offline, sender=sender).open()
    await engine.configure({'policy': {'enabled': True, 'cooldown': 1}, 'channels': {'webhook': {'enabled': True, 'url': 'https://example.invalid/secret', 'headers': {'Authorization': 'private-token'}}}})
    return engine


async def test_threshold_restart_recovery(context):
    e = await configured(context.store, offline=True)
    for count in (1, 2, 3, 4):
        await e.event('fetch', '1', count)
    assert len(await e.history()) == 1
    e = await configured(context.store, offline=True)
    await e.event('fetch', '1', 5)
    assert len(await e.history()) == 1
    await e.event('fetch', '1', 0)
    await context.store.execute('UPDATE notify_seen SET last_at=0')
    await e.event('fetch', '1', 3)
    assert [j['event'] for j in reversed(await e.history())] == ['fetch.failed', 'fetch.recovered', 'fetch.failed']
    await e.drain_once()
    assert (await e.history())[-1]['status'] == 'simulated'


async def test_existing_user_first_appearance(context):
    e = await configured(context.store, offline=True)
    await e.baseline()
    for ident in ('1', '2', '-1001', '999', '999'):
        await e.event('user', ident, 0)
    jobs = await e.history()
    assert len(jobs) == 1 and jobs[0]['subject'] == '999'
    # Re-activation/deletion/re-addition never emits another first appearance.
    await context.store.execute('UPDATE notify_seen SET last_at=0')
    await e.event('user', '999', 0)
    assert len(await e.history()) == 1


async def test_no_blocking_and_bounded_retry(context):
    called = []
    async def fail(*args):
        called.append(True)
        raise RuntimeError('https://secret.invalid/private-token')
    e = await configured(context.store, sender=fail)
    await e.event('fetch', '1', 3)
    assert not called  # hook never invokes transport
    for _ in range(3):
        await context.store.execute('UPDATE notify_jobs SET due=0')
        await e.drain_once()
    assert len(called) == 3
    job = (await e.history())[0]
    assert job['status'] == 'failed' and job['attempts'] == 3
    assert 'private-token' not in json.dumps(job)
    for i in range(210):
        await e.event('user', str(i), 0)
    assert len(await e.history()) == 200


async def test_offline_transport_never_called(context):
    async def forbidden(*args):
        pytest.fail('offline sender invoked')
    e = await configured(context.store, offline=True, sender=forbidden)
    assert (await e.test('webhook'))['simulated'] is True
    await e.drain_once()
    assert (await e.history())[0]['status'] == 'simulated'


async def test_config_redaction_authorization(logged):
    c = logged.client
    headers = {'Origin': ORIGIN}
    r = await c.patch('/api/notifications', headers=headers, json={'channels': {'webhook': {'enabled': True, 'url': 'https://example.invalid/secret', 'headers': {'Authorization': 'private-token'}}}})
    assert r.status == 200
    body = await r.text()
    assert 'private-token' not in body and 'example.invalid' not in body
    assert await logged.store.rows('SELECT * FROM notify_jobs') == []
    for permission in ('read', 'write'):
        auth = await token(logged, permission)
        assert (await c.get('/api/notifications', headers=auth)).status == 403
        assert (await c.post('/api/notifications/test', headers=auth, json={'channel': 'webhook'})).status == 403
    for value in ({'url': 'file:///etc/passwd'}, {'headers': {'Host': 'evil'}}, {'headers': {'X-Key': 'x\ny'}}):
        assert (await c.patch('/api/notifications', headers=headers, json={'channels': {'webhook': value}})).status == 400


async def test_worker_shutdown_and_restart_persistence(tmp_path):
    store = await Store(tmp_path / 'console.sqlite3').open()
    e = await configured(store, offline=True)
    await e.event('fetch', '1', 3)
    await store.close()
    store = await Store(tmp_path / 'console.sqlite3').open()
    e = await Notifications(store, offline=True).open()
    assert len(await e.history()) == 1
    e.start()
    await asyncio.sleep(0.05)
    await e.close()
    assert e.task is None
    assert (await e.history())[0]['status'] == 'simulated'
    assert store.path.stat().st_mode & 0o777 == 0o600
    await store.close()


async def test_real_monitor_path(context, monkeypatch):
    from src.management import notifications
    from src.monitor._monitor import Monitor
    from src import web
    e = await configured(context.store, offline=True)
    monkeypatch.setattr(notifications, 'active', e)
    result = SimpleNamespace(status=500, rss_d=None, error='failure', url=context.feed.link)
    async def fetch(*args, **kwargs):
        return result
    monkeypatch.setattr(web, 'feed_get', fetch)
    monitor = Monitor()
    for _ in range(4):
        await monitor._do_monitor_a_feed(context.feed, datetime.now(timezone.utc))
    assert context.feed.error_count == 4
    assert len(await e.history()) == 1
    result.status = 304
    await monitor._do_monitor_a_feed(context.feed, datetime.now(timezone.utc))
    assert context.feed.error_count == 0
    await context.store.execute('UPDATE notify_seen SET last_at=0')
    result.status = 500
    for _ in range(3):
        await monitor._do_monitor_a_feed(context.feed, datetime.now(timezone.utc))
    assert [j["event"] for j in reversed(await e.history())] == ["fetch.failed", "fetch.recovered", "fetch.failed"]


async def test_real_subscription_path(context, monkeypatch):
    from src.management import notifications
    from src.command import inner
    from src import db
    e = await configured(context.store, offline=True)
    await e.baseline()
    monkeypatch.setattr(notifications, 'active', e)
    await db.User.create(id=999, state=1)
    result = await inner.sub.sub(999, context.feed.link)
    assert result['sub'] is not None
    assert len(await e.history()) == 1
    await inner.sub.sub(999, context.feed.link)
    assert len(await e.history()) == 1


async def test_cooldown_and_concurrent_idempotency(context):
    e = await configured(context.store, offline=True)
    await asyncio.gather(*(e.event('fetch', '1', 3) for _ in range(10)))
    assert len(await e.history()) == 1
    await e.event('fetch', '1', 0)
    await e.event('fetch', '1', 3)
    # One recovery notice; the new failure within the cooldown is suppressed.
    assert [j['event'] for j in reversed(await e.history())] == ['fetch.failed', 'fetch.recovered']
    # Cooldown suppresses this whole failure episode, not a late repeat.
    await context.store.execute('UPDATE notify_seen SET last_at=0')
    await e.event('fetch', '1', 4)
    assert len(await e.history()) == 2


async def test_failed_persistence_does_not_break_business(context, monkeypatch):
    from src.management import notifications
    e = await configured(context.store, offline=True)
    monkeypatch.setattr(notifications, 'active', e)
    async def broken(*args):
        raise OSError('disk failure')
    monkeypatch.setattr(e, 'event', broken)
    await notifications.fetch_result(1, 3)
    await notifications.user_seen(999)
    assert e.degraded is True
    monkeypatch.setattr(notifications, 'active', None)
    await notifications.fetch_result(1, 3)
    await notifications.user_seen(999)


@pytest.mark.parametrize('kind', ['bark', 'telegram', 'webhook', 'ntfy'])
async def test_channel_payloads_without_network(context, monkeypatch, kind):
    import aiohttp
    captured = {}
    class Content:
        async def read(self, size):
            return b'{"ok":true,"code":200}'
    class Response:
        status = 200
        content = Content()
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
    class Session:
        def __init__(self, **kwargs):
            assert kwargs['trust_env'] is False
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def post(self, url, **kwargs):
            captured.update(url=url, **kwargs)
            return Response()
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    e = await Notifications(context.store).open()
    cfg = dict(url='https://example.invalid/key', token='123:fake', chat_id='1', topic='test', headers={'X-Test': 'value'})
    await REAL_SEND(e, kind, cfg, dict(event='test', subject='administrator', id=7))
    assert captured['allow_redirects'] is False
    payload = captured['json']
    if kind == 'telegram':
        assert payload['chat_id'] == '1' and captured['url'].endswith('/sendMessage')
    elif kind == 'ntfy':
        assert payload['topic'] == 'test'
        assert captured['headers']['Authorization'] == 'Bearer 123:fake'
    elif kind == 'webhook':
        assert payload['event_id'] == '7'
    else:
        assert payload['title'] and payload['body'] and 'administrator' not in payload['body']
    e.offline = True
    with pytest.raises(RuntimeError, match='Offline'):
        await REAL_SEND(e, kind, cfg, {})


async def test_real_bot_gatekeeper_first_use_and_denied(context, monkeypatch):
    from telethon import events
    from src import env
    from src.command import utils
    from src.management import notifications
    e = await configured(context.store, offline=True)
    await e.baseline()
    monkeypatch.setattr(notifications, 'active', e)
    monkeypatch.setattr(env, 'MULTIUSER', True)
    called = []
    async def sender():
        return SimpleNamespace(first_name='Test', last_name=None, lang_code='en')
    async def respond(*args, **kwargs):
        pass
    monkeypatch.setattr(utils, 'respond_or_answer', respond)
    event = SimpleNamespace(chat_id=999, sender_id=999, raw_text='/start', get_sender=sender, pattern_match=None, is_private=True)
    async def handler(event, **kwargs):
        called.append(True)
    denied = utils.command_gatekeeper(handler, only_manager=True)
    with pytest.raises(events.StopPropagation):
        await denied(event)
    assert await e.history() == []
    allowed = utils.command_gatekeeper(handler)
    for _ in range(2):
        with pytest.raises(events.StopPropagation):
            await allowed(event)
    assert len(called) == 2
    assert len(await e.history()) == 1


async def test_shutdown_during_send_leaves_recoverable_job(context):
    entered = asyncio.Event()
    async def slow(*args):
        entered.set()
        await asyncio.Event().wait()
    e = await configured(context.store, sender=slow)
    await e.event('fetch', '1', 3)
    e.start()
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.wait_for(e.close(), 1)
    assert (await e.history())[0]['status'] == 'pending'
    restarted = await Notifications(context.store, offline=True).open()
    await restarted.drain_once()
    assert (await restarted.history())[0]['status'] == 'simulated'


async def test_atomic_event_rollback(context, monkeypatch):
    e = await configured(context.store, offline=True)
    original = e.enqueue
    async def interrupted(*args):
        raise OSError('write interrupted')
    monkeypatch.setattr(e, 'enqueue', interrupted)
    await e.safe_event('fetch', '1', 3)
    assert e.degraded
    assert await context.store.rows("SELECT * FROM notify_seen WHERE subject='1'") == []
    monkeypatch.setattr(e, 'enqueue', original)
    await e.safe_event('fetch', '1', 3)
    assert len(await e.history()) == 1


async def test_guard_requires_bark_and_filters_old_items(context):
    from src.management.service import Problem
    e = await configured(context.store, offline=True)
    now = datetime(2026, 1, 5, tzinfo=timezone.utc)
    entries = [{'published': '2026-01-01T00:00:00Z'}, {'published': '2026-01-02T00:00:00Z'}, {}]
    assert await e.protect(1, entries, now) == (entries, [])
    for policy in ({'guard_enabled': True}, {'guard_limit': True}, {'guard_hours': 0}):
        with pytest.raises(Problem):
            await e.configure({'policy': policy})
    await e.configure({'policy': {'guard_enabled': True},
                       'channels': {'bark': {'enabled': True, 'url': 'https://example.invalid/private'}}})
    with pytest.raises(Problem):
        await e.configure({'channels': {'bark': None}})
    old = [dict(guid=str(i), published='2026-01-01T23:59:59Z') for i in range(21)]
    fresh = [dict(guid=str(100+i), published='2026-01-04T23:55:00Z') for i in range(100)]
    other = [entries[1], {}, {'updated': '2020-01-01T00:00:00Z'}, {'published': 'invalid'}]
    for fid, batch in enumerate((fresh, old[:20], old[:20] + fresh + other, other * 10), 10):
        assert await e.protect(fid, batch, now) == (batch, [])
    assert not await e.history()
    mixed = old[:10] + fresh + old[10:] + other
    assert await e.protect(1, mixed, now) == (fresh + other, old)
    assert [job['channel'] for job in await e.history()] == ['bark']


async def _configure_dual(store, offline=True, **policy_overrides):
    engine = await Notifications(store, offline=offline).open()
    policy = {'enabled': True, 'threshold': 3, 'cooldown': 1, 'digest_window': 900, **policy_overrides}
    await engine.configure({
        'policy': policy,
        'channels': {
            'bot': {'enabled': True},
            'bark': {'enabled': True, 'url': 'https://example.invalid/bark-secret'},
        },
    })
    return engine


async def test_source_group_extraction_and_redaction():
    from src.management.notifications import source_group
    assert source_group('https://rss.xxu.do/weibo/user/12345?code=secret999', 1) == 'rss.xxu.do/weibo'
    assert source_group('https://RSS.XXU.DO/Twitter/user/abc#frag', 2) == 'rss.xxu.do/twitter'
    assert source_group('https://feed.xxu.do/feeds/42?token=abc', 3) == 'feed.xxu.do/feeds'
    assert source_group('https://github.com/user.atom', 4) == 'github.com'
    assert source_group('https://example.com/0123456789abcdef0123/rss.xml', 5) == 'example.com'
    assert source_group('https://user:pass@example.com/a/b?k=v', 6) == 'example.com/a'
    assert source_group('', 7) == 'feed:7'
    assert source_group('not-a-url', 8) == 'feed:8'


async def test_burst_failures_first_immediate_then_single_digest(context):
    from src import db
    feeds = [
        await db.Feed.create(link=f'https://rss.xxu.do/weibo/user/{i}?code=secret{i}', title=f'Weibo {i}')
        for i in range(1, 6)
    ]
    e = await _configure_dual(context.store, offline=True)
    for feed in feeds:
        await e.event('fetch', str(feed.id), 3)
    jobs = list(reversed(await e.history()))
    assert len(jobs) == 4
    assert [(j['channel'], j['event'], j['subject']) for j in jobs[:2]] == [
        ('bot', 'fetch.failed', str(feeds[0].id)),
        ('bark', 'fetch.failed', str(feeds[0].id)),
    ]
    assert [(j['channel'], j['event']) for j in jobs[2:]] == [
        ('bot', 'fetch.failed.digest'),
        ('bark', 'fetch.failed.digest'),
    ]
    batch_id = jobs[2]['subject']
    assert jobs[3]['subject'] == batch_id
    assert jobs[2]['due'] >= jobs[2]['created'] + 899

    # Restart preserves the pending digest batch and drains both channels cleanly.
    restarted = await Notifications(context.store, offline=True).open()
    await context.store.execute('UPDATE notify_jobs SET due=0')
    title, body = await restarted.compose(jobs[2])
    assert '4' in title and '5' in body
    assert 'rss.xxu.do/weibo' in body
    assert 'secret' not in title and 'secret' not in body
    for _ in range(4):
        assert await restarted.drain_once()
    for j in await restarted.history():
        assert j['status'] == 'simulated'
    states = await context.store.rows('SELECT subject, alerted, fail_batch FROM notify_fetch_state ORDER BY subject')
    assert all(row['alerted'] == 1 and row['fail_batch'] is None for row in states)
    diag = await context.store.diagnostics.history({'category': 'notification'})
    digest_diags = [d for d in diag['items'] if d['feed_id'] is not None]
    assert all(d['feed_id'] == str(feeds[0].id) for d in digest_diags)


async def test_transient_failure_in_pending_digest_is_cancelled_on_recovery(context):
    from src import db
    feeds = [
        await db.Feed.create(link=f'https://rss.xxu.do/weibo/user/{10 + i}?code=sec{i}', title=f'WB {i}')
        for i in range(3)
    ]
    e = await _configure_dual(context.store, offline=True)
    for feed in feeds:
        await e.event('fetch', str(feed.id), 3)
    # B and C recover before the failure digest is due.
    await e.event('fetch', str(feeds[1].id), 0)
    await e.event('fetch', str(feeds[2].id), 0)
    events = [j['event'] for j in await e.history()]
    assert 'fetch.recovered' not in events
    assert 'fetch.recovered.digest' not in events
    await context.store.execute('UPDATE notify_jobs SET due=0')
    while await e.drain_once():
        pass
    digest_jobs = [j for j in await e.history() if j['event'] == 'fetch.failed.digest']
    assert len(digest_jobs) == 2
    assert all(j['status'] == 'cancelled' for j in digest_jobs)


async def test_same_group_recovery_waits_until_all_recovered_and_ignores_other_groups(context):
    from src import db
    weibo = [
        await db.Feed.create(link=f'https://rss.xxu.do/weibo/user/{20 + i}?code=s{i}', title=f'微博 {i}')
        for i in range(5)
    ]
    other = await db.Feed.create(link='https://www.mac52ipod.cn/feed/', title='苹果fans博客')
    e = await _configure_dual(context.store, offline=True)
    for feed in [*weibo, other]:
        await e.event('fetch', str(feed.id), 3)
    await context.store.execute('UPDATE notify_jobs SET due=0')
    while await e.drain_once():
        pass

    # Recover first 4 weibo feeds: digest stays deferred and extends up to opened_at + 3 * window.
    for feed in weibo[:4]:
        await e.event('fetch', str(feed.id), 0)
    rec_jobs = [j for j in await e.history() if j['event'] == 'fetch.recovered.digest']
    assert len(rec_jobs) == 2
    assert all(j['status'] == 'pending' and j['due'] > j['created'] for j in rec_jobs)
    assert not [j for j in await e.history() if j['event'] == 'fetch.recovered']

    # Recover the 5th weibo feed: even though `other` is still failing, the group finishes immediately.
    before_last = await context.store.rows("SELECT opened_at, due_at FROM notify_fetch_batches WHERE kind='recovered' AND grp='rss.xxu.do/weibo'")
    assert before_last and before_last[0]['due_at'] <= before_last[0]['opened_at'] + 900 * 3
    await e.event('fetch', str(weibo[4].id), 0)
    rec_jobs = [j for j in await e.history() if j['event'] == 'fetch.recovered.digest']
    assert len(rec_jobs) == 2
    assert all(j['due'] <= j['created'] + 5 for j in rec_jobs)
    title, body = await e.compose(rec_jobs[0])
    assert '全部恢复' in title and '5' in title
    assert 'rss.xxu.do/weibo' in body and '苹果fans博客' not in body
    assert await e.drain_once() and await e.drain_once()
    assert all(j['status'] == 'simulated' for j in await e.history() if j['event'] == 'fetch.recovered.digest')


async def test_same_group_partial_recovery_timeout_digest(context):
    from src import db
    weibo = [
        await db.Feed.create(link=f'https://rss.xxu.do/weibo/user/{30 + i}', title=f'WB-{i}')
        for i in range(4)
    ]
    e = await _configure_dual(context.store, offline=True)
    for feed in weibo:
        await e.event('fetch', str(feed.id), 3)
    await context.store.execute('UPDATE notify_jobs SET due=0')
    while await e.drain_once():
        pass
    await e.event('fetch', str(weibo[0].id), 0)
    await e.event('fetch', str(weibo[1].id), 0)
    rec_jobs = [j for j in await e.history() if j['event'] == 'fetch.recovered.digest']
    assert len(rec_jobs) == 2 and all(j['due'] > j['created'] for j in rec_jobs)
    title, body = await e.compose(rec_jobs[0])
    assert '部分恢复' in title and '2' in title
    assert '已恢复：' in body and 'WB-0' in body and 'WB-1' in body
    assert '仍故障：' in body and 'WB-2' in body and 'WB-3' in body


async def test_cross_group_recovery_burst_coalesces(context):
    from src import db
    feeds = [
        await db.Feed.create(link=f'https://site-{i}.example.org/rss.xml', title=f'Site {i}')
        for i in range(3)
    ]
    e = await _configure_dual(context.store, offline=True)
    for feed in feeds:
        await e.event('fetch', str(feed.id), 3)
    await context.store.execute('UPDATE notify_jobs SET due=0')
    while await e.drain_once():
        pass
    # First recovery sends immediately; next two coalesce into one digest triggered early when all recover.
    await e.event('fetch', str(feeds[0].id), 0)
    await e.event('fetch', str(feeds[1].id), 0)
    await e.event('fetch', str(feeds[2].id), 0)
    history = list(reversed(await e.history()))
    rec_single = [j for j in history if j['event'] == 'fetch.recovered']
    rec_digest = [j for j in history if j['event'] == 'fetch.recovered.digest']
    assert len(rec_single) == 2 and all(j['subject'] == str(feeds[0].id) for j in rec_single)
    assert len(rec_digest) == 2
    assert all(j['due'] <= j['created'] + 5 for j in rec_digest)
    title, body = await e.compose(rec_digest[0])
    assert '2' in title and 'Site 1' in body and 'Site 2' in body


async def test_notify_recovery_toggle_and_digest_window_off(logged):
    from src import db
    c = logged.client
    headers = {'Origin': ORIGIN}
    for bad in ({'digest_window': 30}, {'digest_window': 86401}, {'digest_window': True}, {'notify_recovery': 'yes'}):
        assert (await c.patch('/api/notifications', headers=headers, json={'policy': bad})).status == 400
    resp = await c.patch('/api/notifications', headers=headers, json={
        'policy': {'enabled': True, 'notify_recovery': False, 'digest_window': 0},
        'channels': {'bot': {'enabled': True}},
    })
    assert resp.status == 200
    body = await resp.json()
    assert body['policy']['notify_recovery'] is False and body['policy']['digest_window'] == 0

    from src.management.server import NOTIFICATIONS_KEY
    e = c.server.app[NOTIFICATIONS_KEY]
    feeds = [
        await db.Feed.create(link=f'https://rss.xxu.do/weibo/user/{40 + i}', title=f'T-{i}')
        for i in range(2)
    ]
    for feed in feeds:
        await e.event('fetch', str(feed.id), 3)
    # digest_window=0 emits per-feed failure alerts.
    assert [j['event'] for j in await e.history()] == ['fetch.failed', 'fetch.failed']
    for feed in feeds:
        await e.event('fetch', str(feed.id), 0)
    # notify_recovery=False emits no recovery jobs but clears latched state.
    assert [j['event'] for j in await e.history()] == ['fetch.failed', 'fetch.failed']
    seen = await logged.store.rows("SELECT subject, latched FROM notify_seen WHERE kind='fetch'")
    assert all(row['latched'] == 0 for row in seen)

    # Turning recovery back on with digest_window=0 emits per-feed recovery alerts.
    await c.patch('/api/notifications', headers=headers, json={'policy': {'notify_recovery': True}})
    await logged.store.execute('UPDATE notify_seen SET last_at=0')
    for feed in feeds:
        await e.event('fetch', str(feed.id), 3)
        await e.event('fetch', str(feed.id), 0)
    assert [j['event'] for j in await e.history()].count('fetch.recovered') == 2
