"""End-to-end checks for the Agent boundary. No external deliveries."""
from unittest.mock import AsyncMock, Mock

from src.management import backups, permissions
from src.management.service import Service, inner
from src.management.server import NOTIFICATIONS_KEY


async def agent(ctx, *caps, targets=None, feeds=None):
    _, key = await ctx.store.issue('test integration', 'token', targets=targets, feeds=feeds,
                                   capabilities=permissions.validate(list(caps), targets, feeds))
    return {'Authorization': 'Bearer ' + key}


async def test_new_and_old_contracts_and_admin_isolation(logged):
    c = logged.client
    headers = await agent(logged, *permissions.PRESETS['full'])
    session = await (await c.get('/api/session', headers=headers)).json()
    assert session['permission'] == 'custom' and set(session['capabilities']) == permissions.CAPABILITIES
    for url in ('/api/tokens', '/api/auth/account', '/api/auth/sessions', '/api/feeds/1/fetch-options'):
        assert (await c.get(url, headers=headers)).status == 403
    for url in ('/api/backups/restore', '/api/auth/password', '/api/tokens', '/api/runtime-config/telegraph-tokens'):
        assert (await c.post(url, headers=headers, json={})).status == 403
    spec = await (await c.get('/api/openapi.json', headers=headers)).json()
    assert {(m.upper(), p) for p, ops in spec['paths'].items() for m in ops} == set(permissions.ROUTES)
    _, key = await logged.store.issue('old', 'token', 'write')
    old = {'Authorization': 'Bearer ' + key}
    before = await (await c.get('/api/openapi.json', headers=old)).json()
    assert {(m.upper(), p) for p, ops in before['paths'].items() for m in ops} == set(permissions.LEGACY_ROUTES)
    assert (await c.get('/api/notifications', headers=old)).status == 403


async def test_assistant_has_no_implicit_delete_or_send(logged):
    headers = await agent(logged, *permissions.PRESETS['assistant'])
    c, sid = logged.client, logged.sub.id
    for path in ('/api/targets','/api/subscriptions',f'/api/subscriptions/{sid}',f'/api/subscriptions/{sid}/articles',
                 '/api/guard','/api/diagnostics','/api/notifications','/api/settings','/api/statistics','/api/dashboard'):
        response = await c.get(path, headers=headers)
        assert response.status == 200, path
        if path == '/api/dashboard':
            assert not {'activity', 'attention'}.intersection(await response.json())
    for method, url, body, required in (
            ('DELETE',f'/api/subscriptions/{sid}',None,'subscriptions:delete'),
            ('POST','/api/subscriptions/batch',dict(action='delete', ids=[sid]),'subscriptions:delete'),
            ('PUT',f'/api/feeds/{logged.feed.id}/recipients',dict(mode='replace',targets=[]),'recipients:replace'),
            ('POST',f'/api/subscriptions/{sid}/fetch-now',dict(mode='test_latest',confirm=True),'delivery:test'),
            ('POST','/api/guard/runs/1',dict(action='replay',confirm=True),'guard:replay'),
            ('POST','/api/notifications/test',dict(channel='bark'),'notifications:test'),
            ('POST','/api/system/restart',dict(confirm=True),'system:restart')):
        r = await c.request(method,url,json=body,headers=headers)
        assert r.status == 403, url
        data = await r.json()
        assert data['code'] == 'INSUFFICIENT_PERMISSION' and data['required_permission'] == required
    assert (await c.get(f'/api/subscriptions/{sid}', headers=headers)).status == 200


async def test_notification_grants_and_credentials(logged):
    c = logged.client
    e = c.server.app[NOTIFICATIONS_KEY]
    await e.configure({'channels':{'bark':dict(url='https://example.invalid/hidden',enabled=True,headers={'X-Key':'private'})}})
    headers = await agent(logged, 'notifications:write')
    path = '/api/notifications'
    data = {'policy':{'enabled':True,'guard_enabled':True}}
    assert (await c.patch(path,json=data,headers=headers)).status == 403
    scoped = await agent(logged, 'guard:write','notifications:write',targets=['-1001'])
    assert (await c.patch(path,json=data,headers=scoped)).status == 403
    both = await agent(logged,'guard:write','notifications:write')
    response = await c.patch(path,json=data,headers=both)
    assert response.status == 200 and (await response.json())['policy']['guard_enabled']
    assert 'hidden' not in await response.text() and 'private' not in await response.text()
    changed = await c.patch(path,headers=headers,json={'channels':{'bark':{'url':'https://example.invalid/new'}}})
    assert changed.status == 200 and not (await e.config())['channels']['bark']['headers']


async def test_runtime_and_backups_keep_secrets_local(logged, monkeypatch):
    c = logged.client
    headers = await agent(logged,'backups:read','backups:export','runtime:write')
    data = await (await c.get('/api/runtime-config',headers=headers)).json()
    assert data['items'] and not any(r['sensitive'] for r in data['items'])
    for key in ('TOKEN','T_PROXY','VERIFY_TLS','ERROR_LOGGING_CHAT'):
        assert (await c.patch('/api/runtime-config',headers=headers,json={key:None})).status == 403
    assert (await c.patch('/api/runtime-config',headers=headers,json={'HTTP_TIMEOUT':25})).status == 200
    assert not (await (await c.get('/api/backups',headers=headers)).json())['restore_supported']
    scoped = await agent(logged,'backups:export',targets=['-1001'])
    assert (await c.post('/api/backups/export',headers=scoped,json={})).status == 403
    assert (await c.post('/api/backups/export',headers=headers,json={'notification_secrets':True})).status == 403
    monkeypatch.setattr(backups,'sqlite_path',lambda url:logged.store.path)
    monkeypatch.setattr(backups,'export',lambda main,console,selected:b'{}' if not any(selected.values()) else b'FAIL')
    assert (await c.post('/api/backups/export',headers=headers,json={})).status == 200


async def test_target_operations_and_source_limit(logged):
    c = logged.client
    headers = await agent(logged,'targets:ban','targets:write',targets=['-1001'])
    assert (await c.patch('/api/targets/-1001/role',headers=headers,json={'role':'admin'})).status == 403
    assert (await c.post('/api/targets',headers=headers,json={'id':-1002})).status == 403
    limited = await agent(logged,'targets:write','subscriptions:write',feeds=[logged.feed.id])
    for path in ('/api/targets','/api/targets/-1001/refresh','/api/subscriptions','/api/targets/-1001/opml'):
        assert (await c.post(path,headers=limited,json={})).status == 403


async def test_initial_check_requires_shared_fetch_authority(context, monkeypatch):
    service = Service(context.store, context.gateway)
    service.new_feed_check = Mock()
    monkeypatch.setattr(inner.utils, 'check_sub_limit', AsyncMock(return_value=(False, 0, 0, 0)))
    monkeypatch.setattr(inner.sub, 'sub', AsyncMock(return_value={'sub': context.sub}))
    principal = dict(kind='token', capabilities=['subscriptions:write'], targets=None)
    urls = ['https://new.example/feed']
    await service.add(-1001, urls, principal)
    service.new_feed_check.assert_not_called()
    principal['capabilities'].append('fetch:run')
    await service.add(-1001, urls, dict(principal, targets=['-1001']))
    service.new_feed_check.assert_not_called()
    await service.add(-1001, urls, principal)
    service.new_feed_check.assert_called_once_with([context.sub.id], principal)
