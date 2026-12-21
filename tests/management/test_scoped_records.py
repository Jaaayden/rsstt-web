"""History and guard authorization across two chats sharing the same feed."""
from datetime import datetime, timezone

from test_capabilities import agent
from test_delivery_guard import posts, setup


async def test_log_scope_before_pagination_and_counts(logged):
    c, feed, journal = logged.client, logged.feed.id, logged.store.diagnostics
    headers = await agent(logged, 'logs:read', targets=['-1001'], feeds=[feed])
    for source, target in [(feed, -1001), (feed, None), (feed, -1002), (feed+1, -1001), (None, -1001)]:
        journal.emit('fetch', 'error', 'fetch.failed', '失败', feed_id=source, target_id=target)
    for source in [feed, feed+1]:
        journal.emit_run(source, 'unchanged')
    for path, count in [('diagnostics', 2), ('fetch-runs', 1)]:
        for prefix in ['/api', f'/api/feeds/{feed}']:
            r = await c.get(f'{prefix}/{path}?size=1', headers=headers)
            data = await r.json()
            assert r.status == 200 and data['total'] == count and len(data['items']) == 1
            assert data['items'][0]['feed_id'] == str(feed)
        assert (await c.get(f'/api/feeds/{feed+1}/{path}', headers=headers)).status == 403
    assert (await c.get('/api/diagnostics?target_id=-1002', headers=headers)).status == 403


async def test_guard_review_only_own_destination(logged):
    engine = await setup(logged)
    c, feed = logged.client, logged.feed.id
    await engine.protect(feed, posts(21), datetime.now(timezone.utc), [logged.sub, logged.other])
    headers = await agent(logged, 'guard:write', targets=['-1001'])
    hidden = await agent(logged, 'guard:read', targets=['-1003'])
    runs = await (await c.get('/api/guard', headers=headers)).json()
    other = await (await c.get('/api/guard', headers=hidden)).json()
    assert runs['active'] and not other['items'] and not other['active']
    path = f"/api/guard/runs/{runs['items'][0]['id']}"
    assert (await c.get(path, headers=hidden)).status == 403
    rows = (await (await c.get(path, headers=headers)).json())['items']
    assert len(rows) == 21 and {str(row['target']) for row in rows} == {'-1001'}
    assert (await c.patch(f'/api/guard/feeds/{feed}', headers=headers, json={'mode': 'off'})).status == 403
    for sub, status in [(logged.other, 403), (logged.sub, 200)]:
        body = dict(action='ignore', sub=sub.id, confirm=True)
        assert (await c.post(path, headers=headers, json=body)).status == status
    rows = (await (await c.get(path)).json())['items']
    assert len(rows) == 42
    for row in rows:
        assert row['status'] == ('ignored' if str(row['target']) == '-1001' else 'pending')


async def test_replay_rechecks_token_after_formatting(logged, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from src.management import manual_fetch
    from conftest import ORIGIN

    engine = await setup(logged)
    c = logged.client
    await engine.protect(logged.feed.id, posts(21), datetime.now(timezone.utc), [logged.sub, logged.other])
    run = (await (await c.get('/api/guard')).json())['items'][0]['id']
    path = f'/api/guard/runs/{run}'
    post = (await (await c.get(path)).json())['items'][0]['id']
    ident, secret = await logged.store.issue('test', 'token', targets=['-1001'], capabilities=['guard:replay'])
    headers = {'Authorization': 'Bearer ' + secret}
    send = AsyncMock(return_value=True)

    async def disable(*args):
        r = await c.patch(f'/api/tokens/{ident}', json={'enabled': False}, headers={'Origin': ORIGIN})
        assert r.status == 200
        return SimpleNamespace(send_formatted_post_according_to_sub=send)

    monkeypatch.setattr(manual_fetch, 'get_post_from_entry', disable)
    for sub, status in [(logged.other, 403), (logged.sub, 401)]:
        body = dict(action='replay', sub=sub.id, post=post, confirm=True)
        assert (await c.post(path, headers=headers, json=body)).status == status
    send.assert_not_awaited()
