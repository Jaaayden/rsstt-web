"""Per-feed backfill detection and seven-day administrator review."""
import asyncio
import json
import time
import zlib
from datetime import datetime

from aiohttp import web
from feedparser import FeedParserDict

from . import articles, diagnostics, permissions
from .service import Problem, integer

RETENTION = 7 * 86400
DIGEST = 900
RANGES = {'guard_limit': (2, 1000), 'guard_hours': (1, 8760), 'guard_window': (1, 1440),
          'guard_count': (1, 10000), 'guard_hold': (1, 168)}


def validate(key, value):
    low, high = RANGES[key]
    if type(value) is not int or not low <= value <= high:
        raise Problem('推送保护参数超出范围。')


async def initialize(store):
    async with store.lock:
        await store.db.executescript("""
            CREATE TABLE IF NOT EXISTS guard_feed (
                feed INTEGER PRIMARY KEY, rules TEXT, until_at REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS guard_samples (feed INTEGER, at REAL, count INTEGER, hours INTEGER);
            CREATE INDEX IF NOT EXISTS guard_window ON guard_samples(feed,at);
            CREATE TABLE IF NOT EXISTS guard_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, feed INTEGER, at REAL, total INTEGER,
                blocked INTEGER, reason TEXT, digest INTEGER);
            CREATE INDEX IF NOT EXISTS guard_digest ON guard_runs(digest);
            CREATE TABLE IF NOT EXISTS guard_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER, title TEXT, published TEXT, payload BLOB);
            CREATE INDEX IF NOT EXISTS guard_run ON guard_posts(run);
            CREATE TABLE IF NOT EXISTS guard_review (
                post INTEGER, sub INTEGER, target TEXT, status TEXT, PRIMARY KEY(post,sub));
            UPDATE guard_review SET status='unconfirmed' WHERE status='sending';
        """)
    await cleanup(store, time.time())


async def cleanup(store, now):
    async with store.lock:
        try:
            await store.db.execute('DELETE FROM guard_samples WHERE at<=?', (now - 86400,))
            await store.db.execute('DELETE FROM guard_runs WHERE at<=?', (now - RETENTION,))
            await store.db.execute('DELETE FROM guard_posts WHERE run NOT IN (SELECT id FROM guard_runs)')
            await store.db.execute('DELETE FROM guard_review WHERE post NOT IN (SELECT id FROM guard_posts)')
            await store.db.commit()
        except BaseException:
            await store.db.rollback()
            raise


async def rules(engine, feed):
    cfg = engine._cfg or await engine.config()
    rows = await engine.store.rows('SELECT rules,until_at FROM guard_feed WHERE feed=?', (feed,))
    custom = json.loads(rows[0]['rules']) if rows and rows[0]['rules'] else {}
    policy = cfg['policy']
    return dict(mode=custom.get('mode', 'inherit'), enabled=policy['guard_enabled'],
                until=rows[0]['until_at'] if rows else 0,
                values={k: custom.get(k, policy[k]) for k in RANGES})


def encode_rules(values):
    if not isinstance(values, dict):
        raise Problem('推送保护参数超出范围。')
    mode = values.get('mode')
    if mode not in ('inherit', 'off', 'custom') or set(values) - {'mode'} - RANGES.keys():
        raise Problem('推送保护参数超出范围。')
    for key in values.keys() - {'mode'}:
        validate(key, values[key])
    return None if mode == 'inherit' else json.dumps(values if mode == 'custom' else {'mode': mode})


async def save_rules(store, feed, values):
    data = encode_rules(values)
    await store.execute("""INSERT INTO guard_feed(feed,rules) VALUES (?,?)
                           ON CONFLICT(feed) DO UPDATE SET rules=excluded.rules""", (feed, data))
    if values['mode'] == 'off':
        await release(store, feed)


async def release(store, feed):
    async with store.lock:
        try:
            await store.db.execute('UPDATE guard_feed SET until_at=0 WHERE feed=?', (feed,))
            await store.db.execute('DELETE FROM guard_samples WHERE feed=?', (feed,))
            await store.db.commit()
        except BaseException:
            await store.db.rollback()
            raise


async def one(conn, sql, args=()):
    async with conn.execute(sql, args) as cursor:
        return await cursor.fetchone()


async def protect(engine, cfg, feed, entries, now, subs):
    state = await rules(engine, feed)
    if state['mode'] == 'off':
        return entries, []
    p, at = state['values'], now.timestamp()
    recent, old = [], []
    for entry in entries:
        stamp = articles._published(entry, allow_updated=False)
        if stamp and (now - datetime.fromisoformat(stamp)).total_seconds() > p['guard_hours'] * 3600:
            old.append((entry, stamp))
        else:
            recent.append(entry)
    if not old:
        return entries, []
    store = engine.store
    conn = store.db
    async with store.lock:
        try:
            previous = (await one(conn, """SELECT coalesce(sum(count),0) FROM guard_samples
                WHERE feed=? AND at>? AND hours=?""", (feed, at - p['guard_window'] * 60, p['guard_hours'])))[0]
            if state['until'] > at:
                reason = 'hold'
            elif len(old) > p['guard_limit']:
                reason = 'batch'
            elif previous + len(old) > p['guard_count']:
                reason = 'window'
            else:
                await conn.execute('INSERT INTO guard_samples VALUES (?,?,?,?)', (feed, at, len(old), p['guard_hours']))
                await conn.commit()
                return entries, []
            if reason != 'hold':
                await conn.execute("""INSERT INTO guard_feed(feed,until_at) VALUES (?,?)
                    ON CONFLICT(feed) DO UPDATE SET until_at=excluded.until_at""", (feed, at + p['guard_hold'] * 3600))
                await conn.execute('DELETE FROM guard_samples WHERE feed=?', (feed,))
            last = await one(conn, 'SELECT id,at FROM guard_runs WHERE digest IS NULL AND at>? ORDER BY id DESC LIMIT 1',
                             (at - DIGEST,))
            root = last[0] if last else None
            run = (await conn.execute('INSERT INTO guard_runs(feed,at,total,blocked,reason,digest) VALUES (?,?,?,?,?,?)',
                                      (feed, at, len(entries), len(old), reason, root))).lastrowid
            for entry, stamp in old:
                payload = zlib.compress(json.dumps(entry, ensure_ascii=False, default=str).encode(), 1)
                post = (await conn.execute('INSERT INTO guard_posts(run,title,published,payload) VALUES (?,?,?,?)',
                                           (run, diagnostics.text(entry.get('title') or '—', 500), stamp, payload))).lastrowid
                await conn.executemany("INSERT INTO guard_review VALUES (?,?,?,'pending')",
                                       [(post, sub.id, str(sub.user_id)) for sub in subs])
            # Keep the review records even if the notification queue fails.
            await conn.execute('SAVEPOINT guard_alert')
            try:
                if last is None:
                    subject = f"{feed}:{len(entries)}:{len(old)}:{p['guard_hours']}:{reason}"
                    await engine.enqueue(cfg, 'delivery.guarded', subject, at, only='bark')
                elif not await one(conn, "SELECT id FROM notify_jobs WHERE event='delivery.digest' AND subject=?", (str(root),)):
                    await engine.enqueue(cfg, 'delivery.digest', str(root), last[1] + DIGEST, only='bark')
            except Exception:
                await conn.execute('ROLLBACK TO guard_alert')
                engine.degraded = True
                diagnostics.emit('notification', 'error', 'notification.queue_failed', '推送保护告警入队失败。', feed_id=feed)
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    await engine._diagnostic('delivery', 'warning', 'delivery.guarded', '推送保护已拦截文章。', feed_id=feed,
                             detail=f"{reason} · {p['guard_hours']}h · {len(old)}/{len(entries)}")
    return recent, [entry for entry, _ in old]


async def digest(store, root, T):
    from .. import db
    rows = await store.rows("""SELECT feed,sum(blocked) AS count,sum(total-blocked) AS allowed
        FROM guard_runs WHERE id=? OR digest=? GROUP BY feed ORDER BY count DESC""", (root, root))
    count = sum(r['count'] for r in rows)
    allowed = sum(r['allowed'] for r in rows)
    title = T(f'推送保护 · 15 分钟内拦截 {count} 篇', f'Delivery guard · {count} blocked in 15 min')
    lines = [T(f'共 {len(rows)} 个源，放行 {allowed} 篇（含首次告警批次）。',
               f'{len(rows)} feeds, {allowed} allowed (includes first alert).')]
    for row in rows[:5]:
        feed = await db.Feed.get_or_none(id=row['feed'])
        name = diagnostics.text(feed.title, 80) if feed and feed.title else '#' + str(row['feed'])
        lines.append(f"{name} · {row['count']}")
    return title, '\n'.join(lines)


def install(routes, engine, manual, admin, body):
    store = engine.store
    replay_lock = asyncio.Lock()

    async def scoped_feed(request):
        feed = integer(request.match_info['id'], 'ID', 1, 2**31-1)
        scope = await diagnostics.RecordScope.resolve(manual.service, request['principal'])
        scope.check_feed(feed)
        return feed

    @routes.get('/api/guard/feeds/{id}')
    async def read_rules(request):
        admin(request)
        return web.json_response(await rules(engine, await scoped_feed(request)))

    @routes.patch('/api/guard/feeds/{id}')
    async def patch_rules(request):
        admin(request)
        values = await body(request)
        async with manual.service.mutation, engine.lock:
            feed = await scoped_feed(request)
            await permissions.check_shared(request['principal'], feed)
            if values == {'action': 'release'}:
                await release(store, feed)
            else:
                await save_rules(store, feed, values)
        return web.json_response(await rules(engine, feed))

    @routes.get('/api/guard')
    async def history(request):
        admin(request)
        from .. import db
        page = integer(request.query.get('page', 1), 'page', 1, 100000)
        now = time.time()
        scope = await diagnostics.RecordScope.resolve(manual.service, request['principal'])
        args = []
        where = diagnostics.in_scope('feed', scope.feeds, args)
        active = await store.rows(f'SELECT feed,until_at FROM guard_feed WHERE until_at>? AND {where}', (now, *args))
        if scope.targets is not None:
            targets = diagnostics.in_scope('r.target', scope.targets, args)
            where += f""" AND EXISTS (SELECT 1 FROM guard_posts p JOIN guard_review r ON r.post=p.id
                WHERE p.run=guard_runs.id AND {targets})"""
        items = await store.rows(f"""SELECT id,feed,at,total,blocked,reason FROM guard_runs
            WHERE at>? AND {where} ORDER BY id DESC LIMIT 31 OFFSET ?""", (now-RETENTION, *args, (page-1)*30))
        ids = {r['feed'] for r in items + active}
        names = {f.id: diagnostics.text(f.title, 160) for f in await db.Feed.filter(id__in=list(ids))} if ids else {}
        for row in items + active:
            row['name'] = names.get(row['feed']) or '#' + str(row['feed'])
        return web.json_response(dict(items=items[:30], more=len(items)>30, active=active))

    def review_query(scope, run, *, sub=None, post=None):
        # Historical recipients are immutable. A subscription ID alone cannot authorize a past destination.
        sql = """ FROM guard_posts p JOIN guard_review r ON p.id=r.post JOIN guard_runs b ON b.id=p.run
            WHERE p.run=? AND b.at>?"""
        args = [run, time.time()-RETENTION]
        if sub is not None:
            sql += ' AND r.sub=?'
            args.append(sub)
        if post is not None:
            sql += ' AND p.id=?'
            args.append(post)
        if scope.feeds is not None:
            sql += ' AND ' + diagnostics.in_scope('b.feed', scope.feeds, args)
        if scope.targets is not None:
            sql += ' AND ' + diagnostics.in_scope('r.target', scope.targets, args)
        return sql, args

    @routes.get('/api/guard/runs/{id}')
    async def detail(request):
        admin(request)
        run = integer(request.match_info['id'], 'ID', 1, 2**63-1)
        scope = await diagnostics.RecordScope.resolve(manual.service, request['principal'])
        sql, args = review_query(scope, run)
        rows = await store.rows('SELECT p.id,p.title,p.published,r.sub,r.target,r.status' + sql + ' ORDER BY r.sub,p.id', args)
        if scope.feeds is not None and not rows:
            permissions.deny_scope()
        meta = await store.target_map(list({int(r['target']) for r in rows}))
        for row in rows:
            row['chat'] = (meta.get(row['target']) or {}).get('title') or row['target']
        return web.json_response(dict(items=rows, offline=engine.offline))

    @routes.post('/api/guard/runs/{id}')
    async def review(request):
        admin(request)
        values = await body(request)
        principal = request['principal']
        action = values.get('action')
        permissions.require(principal, 'guard:replay' if action == 'replay' else 'guard:write')
        run = integer(request.match_info['id'], 'ID', 1, 2**63-1)
        sub_id = integer(values.get('sub'), 'ID', 1, 2**31-1)
        if values.get('confirm') is not True:
            raise Problem('请确认操作。')
        if action == 'ignore':
            scope = await diagnostics.RecordScope.resolve(manual.service, principal)
            sql, args = review_query(scope, run, sub=sub_id)
            if scope.feeds is not None and not await store.rows('SELECT 1' + sql + ' LIMIT 1', args):
                permissions.deny_scope()
            await store.execute(f"""UPDATE guard_review SET status='ignored' WHERE sub=? AND status='pending'
                AND post IN (SELECT p.id{sql})""", (sub_id, *args))
            return web.json_response(dict(ok=True))
        if action != 'replay' or engine.offline:
            raise Problem('无法执行补发。', 409)
        post = integer(values.get('post'), 'ID', 1, 2**63-1)

        async def replay_principal():
            if principal['kind'] != 'token':
                return principal
            current = await store.refresh_principal(principal)
            if current is None:
                raise Problem('令牌已失效。', 401)
            permissions.require(current, 'guard:replay')
            return current

        async with replay_lock:
            scope = await diagnostics.RecordScope.resolve(manual.service, await replay_principal())
            sql, args = review_query(scope, run, sub=sub_id, post=post)
            rows = await store.rows('SELECT p.payload,b.feed,r.target,r.status' + sql, args)
            if scope.feeds is not None and not rows:
                permissions.deny_scope()
            if not rows or rows[0]['status'] != 'pending':
                raise Problem('无法执行补发。', 409)
            row = rows[0]

            async def resolve():
                sub = await manual.subscription(sub_id, await replay_principal())
                if sub.feed_id != row['feed'] or str(sub.user_id) != row['target']:
                    raise Problem('无法执行补发。', 409)
                return sub
            sub = await resolve()
            entry = json.loads(zlib.decompress(row['payload']), object_hook=FeedParserDict)
            async with store.lock:
                try:
                    cursor = await store.db.execute("""UPDATE guard_review SET status='sending'
                        WHERE post=? AND sub=? AND status='pending'""", (post, sub_id))
                    await store.db.commit()
                except BaseException:
                    await store.db.rollback()
                    raise
            if not cursor.rowcount:
                raise Problem('无法执行补发。', 409)
            status = 'unconfirmed'
            try:
                await asyncio.wait_for(manual.deliver(sub, entry, resolve, source='replay'), timeout=120)
                status = 'sent'
            finally:
                await store.execute('UPDATE guard_review SET status=? WHERE post=? AND sub=?', (status, post, sub_id))
            return web.json_response(dict(ok=True))
