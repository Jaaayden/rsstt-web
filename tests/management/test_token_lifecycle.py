import asyncio
import json
import subprocess
import sys
import time

import pytest

from src import db
from src.management import backups, permissions
from src.management.notifications import Notifications
from src.management.store import Store, digest
from conftest import ORIGIN
from test_backups import changed, files, sql

WRITE = {'Origin': ORIGIN}


def bearer(secret):
    return {'Authorization': 'Bearer ' + secret}


async def test_grant_updates_rotation_and_revocation(logged):
    c = logged.client
    values = dict(name='Automation', description='Daily review', capabilities=['subscriptions:write'],
                  targets=['-1001'], feeds=[logged.feed.id], days=7, remind_days=3)
    assert (await c.post('/api/tokens', json={k: v for k, v in values.items() if k != 'targets'}, headers=WRITE)).status == 400
    response = await c.post('/api/tokens', json=values, headers=WRITE)
    assert response.status == 201
    created = await response.json()
    ident, initial = created['id'], created['token']
    path = f'/api/tokens/{ident}'

    async def grant():
        payload = await (await c.get('/api/tokens')).json()
        assert initial not in json.dumps(payload) and set(payload['presets']) == set(permissions.PRESETS)
        return next(item for item in payload['items'] if item['id'] == ident)

    async def session(secret, status=200):
        response = await c.get('/api/session', headers=bearer(secret))
        assert response.status == status
        return await response.json()

    item = await grant()
    assert item['enabled'] and item['remind_days'] == 3 and item['description'] == values['description']
    assert item['targets'] == values['targets'] and item['feeds'] == values['feeds']
    assert set(item['capabilities']) == {'subscriptions:read', 'subscriptions:write'}
    assert item['expires_at'] > time.time() + 6 * 86400
    assert (await session(initial))['permission'] == 'custom'
    assert (await c.patch(path, json={'description': 'Edited'}, headers=WRITE)).status == 200
    assert (await grant())['targets'] == values['targets'] and (await grant())['feeds'] == values['feeds']
    assert (await c.patch(path, json={'capabilities': ['unknown:grant']}, headers=WRITE)).status == 400

    assert (await c.post(path + '/rotate', json={'grace_seconds': 42}, headers=WRITE)).status == 400
    response = await c.post(path + '/rotate', json={'grace_seconds': 3600}, headers=WRITE)
    assert response.status == 200
    current = (await response.json())['token']
    await session(initial)
    await session(current)
    assert (await grant())['rotating_until'] > time.time()
    assert (await c.patch(path, json={'description': 'Still rotating'}, headers=WRITE)).status == 200
    await session(initial)

    # A previous secret must never gain new permissions after a grant change.
    assert (await c.patch(path, json={'targets': None, 'feeds': None}, headers=WRITE)).status == 200
    await session(initial, 401)
    assert (await session(current))['targets'] is None
    response = await c.post(path + '/rotate', json={'grace_seconds': 3600}, headers=WRITE)
    previous, current = current, (await response.json())['token']
    await session(previous)
    assert (await c.patch(path, json={'enabled': False}, headers=WRITE)).status == 200
    await session(current, 401)
    await session(previous, 401)
    assert (await c.patch(path, json={'enabled': True}, headers=WRITE)).status == 200
    await session(previous, 401)
    await session(current)

    response = await c.post(path + '/rotate', json={'grace_seconds': 86400}, headers=WRITE)
    previous, current = current, (await response.json())['token']
    await session(previous)
    await logged.store.execute('UPDATE token_meta SET rotating_until=? WHERE id=?', (time.time() - 1, ident))
    await session(previous, 401)
    await session(current)
    response = await c.post(path + '/rotate', json={'grace_seconds': 0}, headers=WRITE)
    current, previous = (await response.json())['token'], current
    await session(previous, 401)
    await session(current)
    assert (await c.patch(path, json={'expires_at': time.time() - 1}, headers=WRITE)).status == 400
    await logged.store.execute('UPDATE credentials SET expires_at=? WHERE id=?', (time.time() - 1, ident))
    await session(current, 401)
    assert (await c.patch(path, json={'days': 2}, headers=WRITE)).status == 200
    await session(current)
    assert (await c.get(path + '/logs', headers=bearer(current))).status == 403
    assert (await c.delete(path, headers=WRITE)).status == 200
    await session(current, 401)
    assert not await logged.store.rows('SELECT * FROM token_meta WHERE id=?', (ident,))
    assert not await logged.store.rows('SELECT * FROM token_events WHERE token_id=?', (ident,))


async def test_request_log_safe_and_bounded(logged):
    c, store = logged.client, logged.store
    ident, secret = await store.issue('Scoped', kind='token', capabilities=['subscriptions:read'], targets=['-1001'])
    assert (await c.get(f'/api/subscriptions/{logged.sub.id}', params={'sensitive': secret}, headers=bearer(secret))).status == 200
    assert (await c.patch(f'/api/subscriptions/{logged.sub.id}', headers=bearer(secret), json={'title': secret})).status == 403
    path = f'/api/tokens/{ident}/logs'
    items = (await (await c.get(path)).json())['items']
    assert len(items) == 2 and items[0]['code'] == 'INSUFFICIENT_PERMISSION'
    assert {r['path'] for r in items} == {'/api/subscriptions/{id}'}
    assert {r['object_id'] for r in items} == {str(logged.sub.id)}
    assert secret not in json.dumps(items) and digest(secret) not in json.dumps(items)
    principal = await store.credential(secret)
    for _ in range(205):
        await store.token_event(principal, 'GET', '/api/session', 200, '127.0.0.1', secret, secret)
    items = (await (await c.get(path)).json())['items']
    assert len(items) == 200 and all(r['object_id'] is None and r['code'] is None for r in items)
    item = (await store.tokens(ident))[0]
    assert item['request_count'] == 207 and item['last_ip'] == '127.0.0.1' and item['last_used_at'] > 0


async def test_existing_token_schema_migration_is_one_time(tmp_path):
    path = tmp_path / 'console.sqlite3'
    now, ident, secret = time.time(), '1234567890abcdef', 'rst_fixture-secret'
    with sql(path) as connection:
        connection.execute('''CREATE TABLE credentials (id TEXT PRIMARY KEY, hash TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL, kind TEXT NOT NULL, permission TEXT NOT NULL, targets TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL)''')
        connection.execute('INSERT INTO credentials VALUES (?,?,?,?,?,?,?,?)',
                           (ident, digest(secret), 'Legacy', 'token', 'write', '["-1001"]', now, now + 86400))
    store = await Store(path).open()
    try:
        principal = await store.credential(secret)
        assert principal['permission'] == 'write' and principal['targets'] == ['-1001'] and principal['capabilities'] is None
        await store.execute('DELETE FROM token_meta WHERE id=?', (ident,))
    finally:
        await store.close()
    store = await Store(path).open()
    try:
        assert await store.credential(secret) is None  # Never backfill a later missing grant.
    finally:
        await store.close()


async def test_token_backup_opt_in_and_legacy_restore(files):
    main, console = files
    options = {'agent_tokens': True}
    legacy = backups.export(main, console, options)
    legacy = changed(legacy, lambda p: (p['manifest']['extensions'].remove('token_meta'), p['data'].pop('console.token_meta')))
    store = await Store(console).open()
    ident, old = await store.issue('Scoped', kind='token', description='Narrow', capabilities=['subscriptions:read'],
                                   targets=['1'], feeds=[1], remind_days=4)
    current = await store.rotate_token(ident, 3600)
    await store.token_event(await store.credential(current), 'GET', '/api/session', 200, '127.0.0.1', None, None)
    disabled_id, disabled = await store.issue('Disabled', kind='token', capabilities=['logs:read'], enabled=False)
    await store.close()

    ordinary = backups.export(main, console)
    data = json.loads(ordinary)['data']
    assert not {'console.credentials', 'console.token_meta', 'console.token_events'} & data.keys()
    full = backups.export(main, console, options)
    data = json.loads(full)['data']
    assert 'console.token_meta' in data and 'console.token_events' not in data
    assert all(secret.encode() not in full for secret in (old, current, disabled, digest(old)))
    with sql(console) as connection:
        connection.execute('UPDATE token_meta SET enabled=0 WHERE id=?', (ident,))
    backups.restore(main, console, full)
    with sql(console) as connection:
        assert connection.execute('SELECT enabled FROM token_meta WHERE id=?', (ident,)).fetchone() == (0,)

    backups.restore(main, console, full, options)
    store = await Store(console).open()
    try:
        principal = await store.credential(current)
        assert principal['capabilities'] == ['subscriptions:read'] and principal['feeds'] == [1] and principal['targets'] == ['1']
        item = (await store.tokens(ident))[0]
        assert item['description'] == 'Narrow' and item['remind_days'] == 4 and item['request_count'] == 1
        assert item['rotating_until'] is None and await store.credential(old) is None
        assert await store.credential(disabled) is None and not (await store.tokens(disabled_id))[0]['enabled']
        assert not await store.rows('SELECT * FROM token_events')
    finally:
        await store.close()

    backups.restore(main, console, legacy, options)
    store = await Store(console).open()
    try:
        item, = await store.tokens()
        assert item['name'] == 'source-token' and item['permission'] == 'read'
        assert item['enabled'] and item['capabilities'] is None and item['feeds'] is None
    finally:
        await store.close()


async def test_import_rejects_missing_or_invalid_grants_and_works_offline(files):
    main, console = files
    store = await Store(console).open()
    ident, _ = await store.issue('Scoped', kind='token', capabilities=['subscriptions:read'], targets=['1'], feeds=[1])
    await store.close()
    raw = backups.export(main, console, {'agent_tokens': True})

    def replace(package, field, value):
        item = package['data']['console.token_meta']
        row = next(r for r in item['rows'] if r[item['columns'].index('id')] == ident)
        row[item['columns'].index(field)] = value

    for field, value in (('capabilities', None), ('capabilities', '["admin"]'), ('feeds', '[true]'),
                         ('enabled', 2), ('id', '0000000000000000')):
        with pytest.raises(backups.BackupError):
            backups.validate(main, console, changed(raw, lambda p: replace(p, field, value)))
    missing = changed(raw, lambda p: (p['manifest']['extensions'].remove('token_meta'), p['data'].pop('console.token_meta')))
    with pytest.raises(backups.BackupError):
        backups.validate(main, console, missing)
    missing = changed(raw, lambda p: p['data']['console.token_meta']['rows'].pop())
    with pytest.raises(backups.BackupError):
        backups.validate(main, console, missing)
    # The early startup restore path must validate custom grants without importing
    # env, the service module or a live bot configuration.
    result = subprocess.run([sys.executable, '-c', 'import sys; from src.management import backups; '
                             'backups.validate(sys.argv[1], sys.argv[2], sys.stdin.buffer.read()); '
                             'assert "src.env" not in sys.modules', str(main), str(console)],
                            input=raw, capture_output=True)
    assert result.returncode == 0, result.stderr.decode()


async def test_bark_expiry_reminders_once_per_expiry_and_only_bark(tmp_path, monkeypatch):
    async def owner(**kwargs):
        return None

    monkeypatch.setattr(db.User, 'get_or_none', owner)
    store = await Store(tmp_path / 'console.sqlite3').open()
    engine = await Notifications(store, offline=True, origin='https://console.invalid').open()
    now = time.time()
    try:
        await engine.configure({'policy': {'enabled': True}, 'channels': {'bot': {'enabled': True},
                                'bark': {'enabled': False, 'url': 'https://example.invalid/bark'}}})
        ident, secret = await store.issue('Automation', kind='token', permission='read', remind_days=1, expires_at=now + 3600)
        for override in ({'enabled': False}, {'remind_days': 0}, {'expires_at': now - 1}, {'expires_at': now + 2 * 86400}):
            await store.issue('Skip', kind='token', permission='read', **{'remind_days': 1, 'expires_at': now + 3600, **override})
        await engine.queue_token_reminders(now)
        assert not await engine.history()
        await engine.configure({'channels': {'bark': {'enabled': True}}})
        await asyncio.gather(*(engine.queue_token_reminders(now) for _ in range(5)))
        job, = await engine.history()
        assert job['channel'] == 'bark' and job['event'] == 'token.expiring' and job['subject'].startswith(ident + ':')
        title, body = await engine.compose(job)
        assert title and 'Automation' in body and 'UTC' in body and '#settings?section=tokens' in body
        assert secret not in body and digest(secret) not in body
        restarted = await Notifications(store, offline=True).open()
        await restarted.queue_token_reminders(now)
        assert len(await restarted.history()) == 1
        assert await restarted.drain_once()
        assert (await restarted.history())[0]['status'] == 'simulated'

        # Updating the expiry makes a separate reminder due; disabling the token
        # before sending cancels stale work and a later re-enable can requeue it.
        await store.execute('UPDATE credentials SET expires_at=? WHERE id=?', (now + 7200, ident))
        await restarted.queue_token_reminders(now)
        assert len(await restarted.history()) == 2
        await store.execute('UPDATE token_meta SET enabled=0 WHERE id=?', (ident,))
        assert await restarted.drain_once()
        assert (await restarted.history())[0]['status'] == 'cancelled'
        await store.execute('UPDATE token_meta SET enabled=1 WHERE id=?', (ident,))
        await restarted.queue_token_reminders(now)
        assert len(await restarted.history()) == 3
        assert await restarted.drain_once()
    finally:
        await store.close()


async def test_bark_reminder_write_failure_rollback_and_worker_startup(tmp_path, monkeypatch):
    store = await Store(tmp_path / 'console.sqlite3').open()
    delivered = asyncio.Event()

    async def send(kind, cfg, job):
        assert kind == 'bark' and job['event'] == 'token.expiring'
        delivered.set()

    engine = await Notifications(store, sender=send).open()
    try:
        ident, _ = await store.issue('Due', kind='token', permission='read', remind_days=1)
        await engine.configure({'policy': {'enabled': True}, 'channels': {'bark': {'enabled': True, 'url': 'https://example.invalid/bark'}}})
        original = engine.enqueue

        async def fail(*args):
            await original(*args)
            raise OSError('interrupted write')

        monkeypatch.setattr(engine, 'enqueue', fail)
        with pytest.raises(OSError):
            await engine.queue_token_reminders()
        assert not await engine.history()
        assert (await store.rows('SELECT reminded_for FROM token_meta WHERE id=?', (ident,)))[0]['reminded_for'] is None
        monkeypatch.setattr(engine, 'enqueue', original)
        engine.start()
        await asyncio.wait_for(delivered.wait(), 2)
    finally:
        await engine.close()
        await store.close()
