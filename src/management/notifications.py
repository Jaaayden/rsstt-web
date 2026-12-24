"""Bounded, persistent administrator notifications; no network in business hooks."""
import asyncio
import contextlib
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import aiohttp

from .service import Problem
from . import delivery_guard

active = None
KINDS = ('bot', 'bark', 'telegram', 'webhook', 'ntfy')
DEFAULT_POLICY = dict(enabled=False, threshold=3, cooldown=3600, new_users=True,
                      notify_recovery=True, digest_window=900,
                      guard_enabled=False, guard_limit=20, guard_hours=72, guard_window=60, guard_count=30, guard_hold=6)


def source_group(link, subject):
    """Group feeds by safe host/first-segment key without leaking query secrets."""
    if link:
        try:
            parsed = urlsplit(link)
            host = (parsed.hostname or '').lower()
            if host:
                segments = [seg for seg in parsed.path.split('/') if seg]
                if (len(segments) >= 2
                        and re.fullmatch(r'[A-Za-z0-9._-]{1,32}', segments[0])
                        and not re.fullmatch(r'[0-9a-fA-F]{16,}', segments[0])):
                    return f'{host}/{segments[0].lower()}'
                return host
        except (ValueError, TypeError):
            pass
    return f'feed:{subject}'


async def _one(conn, sql, args=()):
    async with conn.execute(sql, args) as cursor:
        return await cursor.fetchone()


class NotificationDeliveryError(RuntimeError):
    """Safe transport metadata, without endpoint, credentials or response body."""
    def __init__(self, reason, status=None, provider_code=None):
        super().__init__(reason)
        self.reason, self.status, self.provider_code = reason, status, provider_code


def _failure_detail(error):
    context = {'exception_type': type(error).__name__}
    detail = type(error).__name__
    status = getattr(error, 'status', None)
    if isinstance(status, int) and 100 <= status <= 599:
        context['http_status'] = status
    if isinstance(error, NotificationDeliveryError):
        detail += '; ' + error.reason
        if type(error.provider_code) is int:
            detail += f'; provider_code={error.provider_code}'
    errno = getattr(getattr(error, 'os_error', error), 'errno', None)
    if type(errno) is int:
        detail += f'; errno={errno}'
    return detail, context


async def fetch_result(feed_id, error_count):
    if active:
        await active.safe_event('fetch', str(feed_id), error_count)


async def user_seen(user_id):
    if active:
        await active.safe_event('user', str(user_id), 0)


class Notifications:
    def __init__(self, store, offline=False, sender=None, origin=None):
        self.store, self.offline = store, offline
        self.origin = (origin or '').rstrip('/')
        self.sender = sender or self.send
        self.task = None
        self.lock = asyncio.Lock()
        self.degraded = False
        self._cfg = None             # cached notify_config; refreshed on every configure()
        self._latched_fetch = None   # feeds currently in an alerted state (None = not loaded yet)

    async def _diagnostic(self, *args, **kwargs):
        journal = getattr(self.store, 'diagnostics', None)
        if journal is not None:
            return await journal.record(*args, **kwargs)
        return False

    async def open(self):
        # Restrict newly created SQLite WAL/SHM files as well as the main database.
        for suffix in ('', '-wal', '-shm'):
            path = str(self.store.path) + suffix
            if os.path.exists(path):
                os.chmod(path, 0o600)
        await self.store.execute('CREATE TABLE IF NOT EXISTS notify_config (id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
        await self.store.execute('CREATE TABLE IF NOT EXISTS notify_seen (kind TEXT, subject TEXT, latched INTEGER DEFAULT 0, last_at REAL DEFAULT 0, PRIMARY KEY(kind,subject))')
        await self.store.execute('CREATE TABLE IF NOT EXISTS notify_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, event TEXT, subject TEXT, status TEXT, attempts INTEGER DEFAULT 0, due REAL, created REAL)')
        await self.store.execute('CREATE TABLE IF NOT EXISTS notify_fetch_state (subject TEXT PRIMARY KEY, grp TEXT NOT NULL, alerted INTEGER NOT NULL DEFAULT 0, fail_batch INTEGER)')
        await self.store.execute("CREATE TABLE IF NOT EXISTS notify_fetch_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, grp TEXT NOT NULL DEFAULT '', opened_at REAL NOT NULL, due_at REAL NOT NULL, root_subject TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'open')")
        await self.store.execute("CREATE TABLE IF NOT EXISTS notify_fetch_items (batch_id INTEGER NOT NULL, subject TEXT NOT NULL, grp TEXT NOT NULL DEFAULT '', at REAL NOT NULL, PRIMARY KEY(batch_id, subject))")
        await self.store.execute('CREATE INDEX IF NOT EXISTS notify_fetch_batches_lookup ON notify_fetch_batches(kind, state, grp)')
        await delivery_guard.initialize(self.store)
        return self

    async def baseline(self):
        from .. import db
        # Existing users are never treated as newly arrived after enabling/upgrading.
        async for user in db.User.all():
            await self.store.execute("INSERT OR IGNORE INTO notify_seen(kind,subject,latched) VALUES ('user',?,1)", (str(user.id),))

    async def config(self):
        rows = await self.store.rows('SELECT value FROM notify_config WHERE id=1')
        self._cfg = json.loads(rows[0]['value']) if rows else dict(policy=DEFAULT_POLICY.copy(), channels={})
        self._cfg['policy'] = {**DEFAULT_POLICY, **self._cfg['policy']}
        return json.loads(json.dumps(self._cfg))

    async def _fetch_is_routine(self, subject, count):
        """True when a fetch result cannot change any notification state.

        A healthy feed below the threshold that was not alerted before needs no
        database round trip; this runs after every fetch (hundreds per hour).
        """
        if self._latched_fetch is None:
            rows = await self.store.rows("SELECT subject FROM notify_seen WHERE kind='fetch' AND latched=1")
            self._latched_fetch = {row['subject'] for row in rows}
        if self._cfg is None:
            await self.config()
        return subject not in self._latched_fetch and count < self._cfg['policy']['threshold']

    async def summary(self):
        cfg = await self.config()
        return dict(policy=cfg['policy'], channels={k: dict(enabled=v['enabled'], configured=True) for k, v in cfg['channels'].items()}, offline=self.offline, degraded=self.degraded)

    async def configure(self, values):
        async with self.lock:
            if set(values) - {'policy', 'channels'}:
                raise Problem('通知配置字段无效。')
            cfg = await self.config()
            policy = values.get('policy', {})
            if not isinstance(policy, dict) or set(policy) - set(DEFAULT_POLICY):
                raise Problem('通知策略字段无效。')
            for k, v in policy.items():
                if k in ('enabled', 'new_users', 'notify_recovery', 'guard_enabled'):
                    if type(v) is not bool:
                        raise Problem('通知开关必须为布尔值。')
                elif k in delivery_guard.RANGES:
                    delivery_guard.validate(k, v)
                elif k == 'digest_window':
                    if type(v) is not int or not (v == 0 or 60 <= v <= 86400):
                        raise Problem('汇总窗口为 0（关闭）或 60–86400 秒。')
                elif type(v) is not int or not (1 <= v <= (100 if k == 'threshold' else 604800)):
                    raise Problem('阈值为 1–100，冷却为 1–604800 秒。')
            cfg['policy'].update(policy)
            channels = values.get('channels', {})
            if not isinstance(channels, dict) or set(channels) - set(KINDS):
                raise Problem('通知渠道无效。')
            for kind, value in channels.items():
                if value is None:
                    cfg['channels'].pop(kind, None)
                    continue
                if not isinstance(value, dict):
                    raise Problem('渠道配置必须为对象。')
                channel = {**cfg['channels'].get(kind, {}), **value}
                if kind == 'bot':
                    if set(channel) != {'enabled'} or type(channel['enabled']) is not bool:
                        raise Problem('渠道字段无效。')
                    cfg['channels'][kind] = channel
                    continue
                allowed = {'enabled', 'url', 'headers'} if kind in ('bark', 'webhook') else {'enabled', 'token', 'chat_id'} if kind == 'telegram' else {'enabled', 'url', 'token', 'topic'}
                if set(channel) - allowed or type(channel.get('enabled')) is not bool:
                    raise Problem('渠道字段无效。')
                if any(not isinstance(v, str) or len(v) > 2048 for k, v in channel.items() if k not in ('enabled', 'headers')):
                    raise Problem('渠道文本字段无效。')
                if kind == 'telegram':
                    if not re.fullmatch(r'\d{1,20}:[A-Za-z0-9_-]{20,100}', channel.get('token', '')) or not re.fullmatch(r'-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,64}', channel.get('chat_id', '')):
                        raise Problem('Telegram Token 或接收者格式无效。')
                else:
                    url = channel.get('url', '')
                    try:
                        parsed = urlsplit(url)
                        valid = len(url) <= 2048 and parsed.scheme in ('http', 'https') and parsed.hostname and not (parsed.username or parsed.password or parsed.fragment)
                    except (ValueError, TypeError):
                        valid = False
                    if not valid:
                        raise Problem('请填写有效的 HTTP(S) 通知地址。')
                headers = channel.get('headers', {})
                if not isinstance(headers, dict) or len(headers) > 10:
                    raise Problem('最多设置 10 个自定义请求头。')
                for k, v in headers.items():
                    if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', k) or k.lower() in ('host', 'content-length', 'transfer-encoding', 'connection', 'content-type') or k.lower().startswith('proxy-') or not isinstance(v, str) or len(v) > 1024 or any(c in v for c in '\r\n\0'):
                        raise Problem('自定义请求头无效。')
                if kind == 'ntfy' and (not re.fullmatch(r'[-_A-Za-z0-9]{1,64}', channel.get('topic', '')) or not isinstance(channel.get('token', ''), str) or not re.fullmatch(r'[\x21-\x7e]{0,256}', channel.get('token', ''))):
                    raise Problem('ntfy topic 或 Token 无效。')
                cfg['channels'][kind] = channel
            if cfg['policy']['guard_enabled'] and not (
                    cfg['policy']['enabled'] and cfg['channels'].get('bark', {}).get('enabled')):
                raise Problem('推送保护需要启用通知和 Bark。请先配置 Bark，或先关闭推送保护。')
            await self.store.execute('INSERT OR REPLACE INTO notify_config VALUES (1,?)', (json.dumps(cfg),))
            self._cfg = json.loads(json.dumps(cfg))  # keep the fast path's threshold current
        return await self.summary()

    async def protect(self, feed_id, entries, now, subs=()):
        async with self.lock:
            cfg = self._cfg or await self.config()
            if not cfg['policy']['guard_enabled']:
                return entries, []
            return await delivery_guard.protect(self, cfg, feed_id, entries, now, subs)

    async def safe_event(self, kind, subject, count):
        try:
            await self.event(kind, subject, count)
            self.degraded = False
        except Exception as error:
            # Never log exceptions containing endpoint credentials or source URLs.
            self.degraded = True
            detail, context = _failure_detail(error)
            await self._diagnostic('notification', 'error', 'notification.queue_failed', '通知任务处理失败。',
                                     detail=detail, feed_id=subject if kind == 'fetch' else None,
                                     target_id=subject if kind == 'user' else None,
                                     context={**context, 'stage': 'queue', 'status': 'failed'})

    async def _feed_group(self, subject):
        try:
            from .. import db
            feed = await db.Feed.get_or_none(id=int(subject))
            return source_group(feed.link if feed else '', subject)
        except Exception:
            return f'feed:{subject}'

    async def event(self, kind, subject, count):
        if kind == 'fetch' and await self._fetch_is_routine(subject, count):
            return
        async with self.lock:
            cfg = await self.config()
            p = cfg['policy']
            rows = await self.store.rows('SELECT * FROM notify_seen WHERE kind=? AND subject=?', (kind, subject))
            old = rows[0] if rows else dict(latched=0, last_at=0)
            if kind == 'user' and old['latched']:
                return
            reached = kind == 'user' or count >= p['threshold']
            now = time.time()
            trigger = reached and not old['latched'] and now - old['last_at'] >= p['cooldown']
            # A feed that alerted earlier and now fetches cleanly gets one recovery notice.
            recovered = kind == 'fetch' and old['latched'] and count == 0
            resolved_grp = None
            if kind == 'fetch' and (trigger or recovered or (reached and not old['latched'])):
                need_grp = not recovered
                if recovered:
                    st_check = await self.store.rows('SELECT grp FROM notify_fetch_state WHERE subject=?', (subject,))
                    need_grp = not st_check
                if need_grp:
                    resolved_grp = await self._feed_group(subject)
            # State and jobs commit together: crash cannot consume an event without its job.
            async with self.store.lock:
                conn = self.store.db
                try:
                    await conn.execute('INSERT OR REPLACE INTO notify_seen VALUES (?,?,?,?)', (kind, subject, int(reached), now if trigger else old['last_at']))
                    if kind == 'user':
                        if trigger and p['enabled'] and p['new_users']:
                            await self.enqueue(cfg, 'user.first_seen', subject, now)
                    elif reached and not old['latched'] and not trigger:
                        await conn.execute(
                            'INSERT OR REPLACE INTO notify_fetch_state(subject,grp,alerted,fail_batch) VALUES (?,?,0,NULL)',
                            (subject, resolved_grp),
                        )
                    elif trigger and not p['enabled']:
                        await conn.execute(
                            'INSERT OR REPLACE INTO notify_fetch_state(subject,grp,alerted,fail_batch) VALUES (?,?,0,NULL)',
                            (subject, resolved_grp),
                        )
                    elif trigger and p['enabled']:
                        await conn.execute(
                            "DELETE FROM notify_fetch_items WHERE subject=? AND batch_id IN "
                            "(SELECT id FROM notify_fetch_batches WHERE kind='recovered' AND state='open')",
                            (subject,),
                        )
                        window = p['digest_window']
                        if window == 0:
                            await conn.execute(
                                'INSERT OR REPLACE INTO notify_fetch_state(subject,grp,alerted,fail_batch) VALUES (?,?,1,NULL)',
                                (subject, resolved_grp),
                            )
                            await self.enqueue(cfg, 'fetch.failed', subject, now)
                        else:
                            await conn.execute(
                                "UPDATE notify_fetch_batches SET state='sealed' WHERE kind='failed' AND state='open' AND due_at<=?",
                                (now,),
                            )
                            batch = await _one(
                                conn,
                                "SELECT id, opened_at, due_at, root_subject FROM notify_fetch_batches "
                                "WHERE kind='failed' AND state='open' AND due_at>? ORDER BY id DESC LIMIT 1",
                                (now,),
                            )
                            joined = False
                            if batch is not None:
                                has_items = bool(await _one(conn, 'SELECT 1 FROM notify_fetch_items WHERE batch_id=? LIMIT 1', (batch[0],)))
                                root_still_latched = bool(await _one(conn, "SELECT 1 FROM notify_seen WHERE kind='fetch' AND subject=? AND latched=1", (batch[3],)))
                                if has_items or (root_still_latched and subject != batch[3]):
                                    await conn.execute(
                                        'INSERT OR REPLACE INTO notify_fetch_items(batch_id,subject,grp,at) VALUES (?,?,?,?)',
                                        (batch[0], subject, resolved_grp, now),
                                    )
                                    await conn.execute(
                                        'INSERT OR REPLACE INTO notify_fetch_state(subject,grp,alerted,fail_batch) VALUES (?,?,0,?)',
                                        (subject, resolved_grp, batch[0]),
                                    )
                                    if not await _one(conn, "SELECT id FROM notify_jobs WHERE event='fetch.failed.digest' AND subject=? AND status='pending'", (str(batch[0]),)):
                                        await self.enqueue(cfg, 'fetch.failed.digest', str(batch[0]), now, due=batch[2])
                                    joined = True
                                else:
                                    await conn.execute("UPDATE notify_fetch_batches SET state='sealed' WHERE id=?", (batch[0],))
                            if not joined:
                                await conn.execute(
                                    "INSERT INTO notify_fetch_batches(kind,grp,opened_at,due_at,root_subject,state) VALUES ('failed','',?,?,?,'open')",
                                    (now, now + window, subject),
                                )
                                await conn.execute(
                                    'INSERT OR REPLACE INTO notify_fetch_state(subject,grp,alerted,fail_batch) VALUES (?,?,1,NULL)',
                                    (subject, resolved_grp),
                                )
                                await self.enqueue(cfg, 'fetch.failed', subject, now)
                    elif recovered:
                        st_row = await _one(conn, 'SELECT grp, alerted, fail_batch FROM notify_fetch_state WHERE subject=?', (subject,))
                        if st_row is not None:
                            grp, was_alerted, fail_batch = st_row[0], bool(st_row[1]), st_row[2]
                        else:
                            grp, was_alerted, fail_batch = resolved_grp, True, None
                        await conn.execute('DELETE FROM notify_fetch_state WHERE subject=?', (subject,))
                        await conn.execute(
                            "UPDATE notify_fetch_batches SET state='sealed' "
                            "WHERE kind='failed' AND state='open' AND root_subject=? "
                            "AND NOT EXISTS (SELECT 1 FROM notify_fetch_items WHERE batch_id=notify_fetch_batches.id)",
                            (subject,),
                        )
                        if not was_alerted:
                            if fail_batch is not None:
                                await conn.execute('DELETE FROM notify_fetch_items WHERE batch_id=? AND subject=?', (fail_batch, subject))
                        elif p['enabled'] and p['notify_recovery']:
                            window = p['digest_window']
                            if window == 0:
                                await self.enqueue(cfg, 'fetch.recovered', subject, now)
                            else:
                                await conn.execute(
                                    "UPDATE notify_fetch_batches SET state='sealed' WHERE kind='recovered' AND state='open' AND due_at<=?",
                                    (now,),
                                )
                                grp_batch = await _one(
                                    conn,
                                    "SELECT id, opened_at, due_at, root_subject FROM notify_fetch_batches "
                                    "WHERE kind='recovered' AND state='open' AND grp=? ORDER BY id DESC LIMIT 1",
                                    (grp,),
                                )
                                remaining_in_group = (await _one(
                                    conn,
                                    """SELECT count(*) FROM notify_seen s
                                       JOIN notify_fetch_state st ON st.subject=s.subject
                                       WHERE s.kind='fetch' AND s.latched=1 AND s.subject!=?
                                         AND st.grp=? AND (st.alerted=1 OR st.fail_batch IS NOT NULL)""",
                                    (subject, grp),
                                ))[0]
                                if grp_batch is not None or remaining_in_group > 0:
                                    if grp_batch is None:
                                        due_at = now if remaining_in_group == 0 else now + window
                                        batch_state = 'sealed' if remaining_in_group == 0 else 'open'
                                        cursor = await conn.execute(
                                            "INSERT INTO notify_fetch_batches(kind,grp,opened_at,due_at,root_subject,state) VALUES ('recovered',?,?,?,?,?)",
                                            (grp, now, due_at, subject, batch_state),
                                        )
                                        bid = cursor.lastrowid
                                        await conn.execute(
                                            'INSERT OR REPLACE INTO notify_fetch_items(batch_id,subject,grp,at) VALUES (?,?,?,?)',
                                            (bid, subject, grp, now),
                                        )
                                        await self.enqueue(cfg, 'fetch.recovered.digest', str(bid), now, due=due_at)
                                    else:
                                        bid, opened_at = grp_batch[0], grp_batch[1]
                                        await conn.execute(
                                            'INSERT OR REPLACE INTO notify_fetch_items(batch_id,subject,grp,at) VALUES (?,?,?,?)',
                                            (bid, subject, grp, now),
                                        )
                                        if remaining_in_group == 0:
                                            new_due = now
                                            await conn.execute("UPDATE notify_fetch_batches SET due_at=?, state='sealed' WHERE id=?", (new_due, bid))
                                        else:
                                            new_due = min(now + window, opened_at + window * 3)
                                            await conn.execute('UPDATE notify_fetch_batches SET due_at=? WHERE id=?', (new_due, bid))
                                        cursor = await conn.execute(
                                            "UPDATE notify_jobs SET due=? WHERE event='fetch.recovered.digest' AND subject=? AND status='pending'",
                                            (new_due, str(bid)),
                                        )
                                        if cursor.rowcount == 0:
                                            await self.enqueue(cfg, 'fetch.recovered.digest', str(bid), now, due=new_due)
                                else:
                                    global_batch = await _one(
                                        conn,
                                        "SELECT id, opened_at, due_at, root_subject FROM notify_fetch_batches "
                                        "WHERE kind='recovered' AND state='open' AND grp='' AND due_at>? ORDER BY id DESC LIMIT 1",
                                        (now,),
                                    )
                                    coalesced = False
                                    if global_batch is not None:
                                        global_has_items = bool(await _one(conn, 'SELECT 1 FROM notify_fetch_items WHERE batch_id=? LIMIT 1', (global_batch[0],)))
                                        if global_has_items or subject != global_batch[3]:
                                            total_remaining = (await _one(
                                                conn,
                                                """SELECT count(*) FROM notify_seen s
                                                   JOIN notify_fetch_state st ON st.subject=s.subject
                                                   WHERE s.kind='fetch' AND s.latched=1 AND s.subject!=?
                                                     AND (st.alerted=1 OR st.fail_batch IS NOT NULL)""",
                                                (subject,),
                                            ))[0]
                                            bid, opened_at = global_batch[0], global_batch[1]
                                            await conn.execute(
                                                'INSERT OR REPLACE INTO notify_fetch_items(batch_id,subject,grp,at) VALUES (?,?,?,?)',
                                                (bid, subject, grp, now),
                                            )
                                            if total_remaining == 0:
                                                new_due = now
                                                await conn.execute("UPDATE notify_fetch_batches SET due_at=?, state='sealed' WHERE id=?", (new_due, bid))
                                            else:
                                                new_due = min(now + window, opened_at + window * 3)
                                                await conn.execute('UPDATE notify_fetch_batches SET due_at=? WHERE id=?', (new_due, bid))
                                            cursor = await conn.execute(
                                                "UPDATE notify_jobs SET due=? WHERE event='fetch.recovered.digest' AND subject=? AND status='pending'",
                                                (new_due, str(bid)),
                                            )
                                            if cursor.rowcount == 0:
                                                await self.enqueue(cfg, 'fetch.recovered.digest', str(bid), now, due=new_due)
                                            coalesced = True
                                        else:
                                            await conn.execute("UPDATE notify_fetch_batches SET state='sealed' WHERE id=?", (global_batch[0],))
                                    if not coalesced:
                                        await conn.execute(
                                            "INSERT INTO notify_fetch_batches(kind,grp,opened_at,due_at,root_subject,state) VALUES ('recovered','',?,?,?,'open')",
                                            (now, now + window, subject),
                                        )
                                        await self.enqueue(cfg, 'fetch.recovered', subject, now)
                    await conn.commit()
                    if kind == 'fetch' and self._latched_fetch is not None:
                        # Only after commit, so a rollback never leaves the cache ahead of the table.
                        (self._latched_fetch.add if reached else self._latched_fetch.discard)(subject)
                except BaseException:
                    await conn.rollback()
                    raise

    async def enqueue(self, cfg, event, subject, now, only=None, due=None):
        due_at = now if due is None else due
        for kind, channel in cfg['channels'].items():
            if channel['enabled'] and (only is None or only == kind):
                await self.store.db.execute('INSERT INTO notify_jobs(channel,event,subject,status,due,created) VALUES (?,?,?,?,?,?)', (kind, event, subject, 'pending', due_at, now))
        # Explicit lossy backpressure: retain newest 200 jobs, including pending jobs.
        await self.store.db.execute('DELETE FROM notify_jobs WHERE id NOT IN (SELECT id FROM notify_jobs ORDER BY id DESC LIMIT 200)')

    async def cleanup_fetch_digests(self, now):
        cutoff = now - 7 * 86400
        async with self.store.transaction() as conn:
            await conn.execute("DELETE FROM notify_fetch_batches WHERE state='sealed' AND due_at<=?", (cutoff,))
            await conn.execute('DELETE FROM notify_fetch_items WHERE batch_id NOT IN (SELECT id FROM notify_fetch_batches)')

    async def queue_token_reminders(self, now=None):
        now = time.time() if now is None else now
        async with self.lock:
            cfg = await self.config()
            if not cfg['policy']['enabled'] or not cfg['channels'].get('bark', {}).get('enabled'):
                return
            # Queue and claim the expiry together, so a failed write or worker
            # restart cannot consume the reminder or enqueue it repeatedly.
            async with self.store.transaction() as db:
                async with db.execute("""SELECT c.id,c.expires_at FROM credentials c JOIN token_meta m ON c.id=m.id
                    WHERE c.kind='token' AND m.enabled=1 AND m.remind_days>0 AND c.expires_at>?
                      AND c.expires_at<=?+m.remind_days*86400 AND m.reminded_for IS NOT c.expires_at
                    ORDER BY c.expires_at""", (now, now)) as cursor:
                    rows = await cursor.fetchall()
                for ident, expires_at in rows:
                    await self.enqueue(cfg, 'token.expiring', f'{ident}:{expires_at}', now, 'bark')
                    await db.execute('UPDATE token_meta SET reminded_for=? WHERE id=?', (expires_at, ident))

    @staticmethod
    def reminder_subject(subject):
        try:
            ident, expiry = subject.split(':', 1)
            return ident, float(expiry)
        except (AttributeError, ValueError):
            return None

    async def expiring_token(self, subject):
        grant = self.reminder_subject(subject)
        if not grant:
            return None
        now = time.time()
        rows = await self.store.rows("""SELECT c.id,c.name,c.expires_at FROM credentials c JOIN token_meta m ON c.id=m.id
            WHERE c.kind='token' AND c.id=? AND c.expires_at=? AND m.enabled=1 AND m.remind_days>0
              AND c.expires_at>? AND c.expires_at<=?+m.remind_days*86400""", (*grant, now, now))
        return rows[0] if rows else None

    async def test(self, channel):
        if channel not in KINDS:
            raise Problem('通知渠道无效。')
        cfg = await self.config()
        if not cfg['channels'].get(channel, {}).get('enabled'):
            raise Problem('请先保存并启用此渠道。')
        async with self.store.lock:
            await self.enqueue(cfg, 'test', 'administrator', time.time(), channel)
            await self.store.db.commit()
        return dict(ok=True, simulated=self.offline, message='离线模式：仅模拟，不会外连。' if self.offline else '已加入测试队列。')

    async def history(self):
        return await self.store.rows('SELECT * FROM notify_jobs ORDER BY id DESC LIMIT 200')

    async def drain_once(self):
        rows = await self.store.rows("SELECT * FROM notify_jobs WHERE status='pending' AND due<=? ORDER BY id LIMIT 1", (time.time(),))
        if not rows:
            return False
        job = rows[0]
        cfg = await self.config()
        channel = cfg['channels'].get(job['channel'])
        attempts = job['attempts'] + 1
        status = 'cancelled'
        failure = None
        started = time.monotonic()
        reminder = job['event'] == 'token.expiring'
        if reminder and job['channel'] == 'bark':
            job['expiring_token'] = await self.expiring_token(job['subject'])
        digest = job['event'] in ('fetch.failed.digest', 'fetch.recovered.digest')
        digest_empty = False
        if digest and channel and channel['enabled'] and cfg['policy']['enabled']:
            try:
                batch_id = int(job['subject'])
            except (TypeError, ValueError):
                digest_empty = True
            else:
                async with self.store.transaction() as conn:
                    await conn.execute("UPDATE notify_fetch_batches SET state='sealed' WHERE id=?", (batch_id,))
                    row = await _one(conn, 'SELECT count(*) FROM notify_fetch_items WHERE batch_id=?', (batch_id,))
                    digest_empty = (row[0] if row else 0) == 0
        if (channel and channel['enabled'] and (cfg['policy']['enabled'] or job['event'] == 'test')
                and (not reminder or job.get('expiring_token'))
                and not digest_empty):
            try:
                if self.offline:
                    status = 'simulated'
                else:
                    await asyncio.wait_for(self.sender(job['channel'], channel, job), timeout=10)
                    status = 'sent'
            except Exception as error:
                failure = error
                status = 'failed' if attempts >= 3 else 'pending'
        due = time.time() + 30 * attempts
        async with self.store.transaction() as db:
            await db.execute('UPDATE notify_jobs SET status=?,attempts=?,due=? WHERE id=?', (status, attempts, due, job['id']))
            if reminder and status == 'cancelled':
                grant = self.reminder_subject(job['subject'])
                if grant:
                    # Re-enabling notifications or changing the reminder window
                    # should allow a still-due reminder which was never sent.
                    await db.execute('UPDATE token_meta SET reminded_for=NULL WHERE id=? AND reminded_for=?', grant)
            if job['event'] == 'fetch.failed.digest' and status in ('sent', 'simulated'):
                try:
                    batch_id = int(job['subject'])
                except (TypeError, ValueError):
                    pass
                else:
                    await db.execute(
                        """UPDATE notify_fetch_state
                           SET alerted=1, fail_batch=NULL
                           WHERE fail_batch=? AND subject IN (
                               SELECT subject FROM notify_fetch_items WHERE batch_id=?
                           )""",
                        (batch_id, batch_id),
                    )
        context = {'channel': job['channel'], 'attempt': attempts, 'status': status, 'stage': 'send',
                   'duration_ms': round((time.monotonic() - started) * 1000)}
        if channel and channel.get('url'):
            try:
                context['source_host'] = urlsplit(channel['url']).hostname
            except ValueError:
                pass
        detail = ''
        if failure is not None:
            detail, error_context = _failure_detail(failure)
            context.update(error_context)
        if status == 'pending':
            context['next_retry_at'] = datetime.fromtimestamp(due, timezone.utc).isoformat()
        code, message, level = {
            'pending': ('notification.retry', '通知投递失败，已安排重试。', 'warning'),
            'failed': ('notification.failed', '通知投递连续失败，已停止重试。', 'error'),
            'sent': ('notification.sent', '通知已发送。', 'info'),
            'simulated': ('notification.simulated', '离线模式：已模拟通知投递。', 'info'),
            'cancelled': ('notification.cancelled', '通知渠道已停用，取消本次投递。', 'info'),
        }[status]
        if reminder and status == 'cancelled':
            message = '令牌到期提醒条件已变化，取消本次投递。'
        elif digest_empty and status == 'cancelled':
            message = '汇总窗口内无可通知项，取消本次投递。'
        await self._diagnostic('notification', level, code, message, detail=detail, context=context,
                                 feed_id=job['subject'] if job['event'] in ('fetch.failed', 'fetch.recovered') else None,
                                 target_id=job['subject'] if job['event'].startswith('user.') else None)
        return True

    async def run(self):
        next_cleanup = time.time() + 3600
        next_token_scan = 0
        while True:
            try:
                if time.monotonic() >= next_token_scan:
                    await self.queue_token_reminders()
                    next_token_scan = time.monotonic() + 60
                if time.time() >= next_cleanup:
                    now = time.time()
                    await delivery_guard.cleanup(self.store, now)
                    await self.cleanup_fetch_digests(now)
                    next_cleanup = now + 3600
                if not await self.drain_once():
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.degraded = True
                detail, context = _failure_detail(error)
                await self._diagnostic('notification', 'error', 'notification.queue_failed', '通知任务处理失败。',
                                         detail=detail, context={**context, 'stage': 'queue', 'status': 'failed'})
                await asyncio.sleep(5)

    def start(self):
        self.task = asyncio.create_task(self.run())

    async def close(self):
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def compose(self, job):
        """Human-readable title/body: names, links and counts instead of event codes."""
        from .. import db, env
        english = False
        try:
            manager = next(iter(env.MANAGER), None)
            owner = await db.User.get_or_none(id=manager) if manager is not None else None
            english = bool(owner and owner.lang and not owner.lang.startswith('zh') and owner.lang != 'null')
        except Exception:
            english = False  # Language lookup is best-effort; fall back to Chinese copy.
        T = (lambda zh, en: en) if english else (lambda zh, en: zh)
        link = lambda path: f'\n{self.origin}/#{path}' if self.origin else ''
        event, subject = job['event'], job['subject']
        try:
            if event in ('fetch.failed', 'fetch.recovered'):
                feed = await db.Feed.get_or_none(id=int(subject))
                name = (feed.title if feed else None) or T(f'订阅源 #{subject}', f'Feed #{subject}')
                url = feed.link if feed else ''
                chats = []
                if feed:
                    ids = await db.Sub.filter(feed_id=feed.id, state=1).values_list('user_id', flat=True)
                    meta = await self.store.target_map(list(ids)[:20])
                    chats = [(meta.get(str(i)) or {}).get('title') or str(i) for i in list(ids)[:5]]
                if event == 'fetch.failed':
                    count = feed.error_count if feed else 0
                    title = T('订阅源抓取失败', 'Feed is failing')
                    body = T(f'「{name}」已连续抓取失败 {count} 次。', f'“{name}” has failed {count} times in a row.')
                else:
                    title = T('订阅源已恢复', 'Feed recovered')
                    body = T(f'「{name}」已恢复正常抓取。', f'“{name}” is fetching normally again.')
                if url:
                    body += f'\n{url}'
                if chats:
                    body += T('\n推送到：', '\nDelivers to: ') + T('、', ', ').join(chats)
                body += link(f'logs?feed={subject}')
            elif event in ('fetch.failed.digest', 'fetch.recovered.digest'):
                from collections import Counter
                from .diagnostics import text
                batch_id = int(subject)
                batches = await self.store.rows(
                    'SELECT grp, opened_at, due_at, root_subject FROM notify_fetch_batches WHERE id=?',
                    (batch_id,),
                )
                if not batches:
                    raise ValueError('Fetch digest batch missing')
                batch = batches[0]
                items = await self.store.rows(
                    'SELECT subject, grp FROM notify_fetch_items WHERE batch_id=? ORDER BY at, subject',
                    (batch_id,),
                )
                subjects = [row['subject'] for row in items]
                still_failing = []
                if event == 'fetch.recovered.digest' and batch['grp'] and not batch['grp'].startswith('feed:'):
                    failing_rows = await self.store.rows(
                        """SELECT s.subject FROM notify_seen s
                           JOIN notify_fetch_state st ON st.subject=s.subject
                           WHERE s.kind='fetch' AND s.latched=1 AND st.grp=?
                             AND (st.alerted=1 OR st.fail_batch IS NOT NULL)
                           ORDER BY s.subject""",
                        (batch['grp'],),
                    )
                    still_failing = [row['subject'] for row in failing_rows]
                lookup_ids = []
                for sid in subjects + still_failing:
                    try:
                        lookup_ids.append(int(sid))
                    except (TypeError, ValueError):
                        pass
                feed_titles = {}
                if lookup_ids:
                    for feed in await db.Feed.filter(id__in=list(set(lookup_ids))):
                        if feed.title:
                            feed_titles[str(feed.id)] = text(feed.title, 80)

                def _label(sid):
                    return feed_titles.get(str(sid)) or f'#{sid}'

                def _list_preview(ids):
                    names = T('、', ', ').join(_label(sid) for sid in ids[:5])
                    if len(ids) > 5:
                        return names + T(f' 等 {len(ids)} 个', f' and {len(ids) - 5} more')
                    return names

                n = len(subjects)
                sep = T('、', ', ')
                group_counts = Counter(row['grp'] for row in items if row['grp'] and not row['grp'].startswith('feed:'))
                if event == 'fetch.failed.digest':
                    mins = max(1, round((batch['due_at'] - batch['opened_at']) / 60))
                    title = T(f'订阅源批量抓取失败 · 新增 {n} 个', f'Multiple feeds failing · {n} more')
                    body = T(
                        f'近 {mins} 分钟内另有 {n} 个订阅源连续抓取失败（含首次告警共 {n + 1} 个）。',
                        f'{n} more feeds failed consecutively in the last {mins} min ({n + 1} total including the first alert).',
                    )
                    if group_counts:
                        dist = sep.join(f'{g} ({c})' for g, c in group_counts.most_common(5))
                        body += T('\n来源分布：', '\nSources: ') + dist
                    if subjects:
                        body += T('\n涉及：', '\nFeeds: ') + _list_preview(subjects)
                    body += link('logs')
                elif batch['grp'] and not batch['grp'].startswith('feed:'):
                    grp = batch['grp']
                    if not still_failing:
                        title = T(f'订阅源已全部恢复 · {n} 个', f'Feeds recovered · {n}')
                        body = T(f'来源 {grp} 的 {n} 个订阅源已全部恢复正常。', f'All {n} feeds from {grp} are fetching normally again.')
                        if subjects:
                            body += '\n' + _list_preview(subjects)
                    else:
                        title = T(f'订阅源部分恢复 · {n} 个', f'Feeds partially recovered · {n}')
                        body = T(
                            f'来源 {grp} 已有 {n} 个订阅源恢复正常，仍有 {len(still_failing)} 个处于故障状态。',
                            f'{n} feeds from {grp} recovered; {len(still_failing)} are still failing.',
                        )
                        if subjects:
                            body += T('\n已恢复：', '\nRecovered: ') + _list_preview(subjects)
                        body += T('\n仍故障：', '\nStill failing: ') + _list_preview(still_failing)
                    body += link('logs')
                else:
                    title = T(f'订阅源批量恢复 · {n} 个', f'Multiple feeds recovered · {n}')
                    body = T(f'另有 {n} 个订阅源已恢复正常抓取。', f'{n} more feeds are fetching normally again.')
                    if group_counts:
                        dist = sep.join(f'{g} ({c})' for g, c in group_counts.most_common(5))
                        body += T('\n来源分布：', '\nSources: ') + dist
                    if subjects:
                        body += T('\n涉及：', '\nFeeds: ') + _list_preview(subjects)
                    body += link('logs')
            elif event == 'delivery.guarded':
                from .diagnostics import text
                *numbers, reason = subject.split(':')
                fid, total, blocked, hours = map(int, numbers)
                feed = await db.Feed.get_or_none(id=fid)
                name = text(feed.title, 120) if feed and feed.title else f'#{fid}'
                title = T(f'推送保护 · 已拦截 {blocked} 篇', f'Delivery guard · {blocked} blocked')
                body = T(f'「{name}」新增 {total} 篇，放行 {total - blocked} 篇。',
                         f'{name}: {total} new, {total - blocked} allowed.')
                why = {'batch': T('单批超限', 'Batch limit'), 'window': T('累计超限', 'Rolling limit'),
                       'hold': T('保护期内', 'Active hold')}[reason]
                body += T(f'旧文超过 {hours} 小时。{why}，7 天内可在管理台补发。',
                          f' Posts older than {hours} h. {why}. Review within 7 days.')
                body += link('settings?section=guard')
            elif event == 'delivery.digest':
                title, body = await delivery_guard.digest(self.store, int(subject), T)
                body += link('settings?section=guard')
            elif event == 'token.expiring':
                from .diagnostics import text
                token = job.get('expiring_token') or await self.expiring_token(subject)
                if token is None:
                    raise ValueError('Token reminder no longer due')
                name = text(token['name'], 320)
                ident = token['id']
                expiry = datetime.fromtimestamp(token['expires_at'], timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
                title = T('API 令牌即将到期', 'API token is expiring')
                body = T(f'「{name}」\nID：{ident}\n到期时间：{expiry}\n请在管理台更新令牌有效期。',
                         f'“{name}”\nID: {ident}\nExpires: {expiry}\nUpdate the token expiry in the console.')
                body += link('settings?section=tokens')
            elif event == 'user.first_seen':
                meta = (await self.store.target_map([int(subject)])).get(str(subject)) or {}
                ident = int(subject)
                if not meta.get('title') and getattr(env, 'bot', None) is not None and not self.offline:
                    # A brand-new chat may not have cached metadata yet; ask Telegram once.
                    try:
                        from telethon.tl.types import Channel, Chat
                        from telethon.utils import get_display_name
                        entity = await asyncio.wait_for(env.bot.get_entity(ident), 5)
                        meta = dict(title=get_display_name(entity), username=getattr(entity, 'username', None),
                                    kind='channel' if isinstance(entity, Channel) and entity.broadcast else
                                    'group' if isinstance(entity, (Channel, Chat)) else 'private')
                    except Exception:
                        meta = {}  # Lookup is best-effort; the notice still carries the numeric ID.
                kind = meta.get('kind') or ('private' if ident > 0 else 'unknown')
                kind_name = {'private': T('私聊用户', 'private user'), 'group': T('群组', 'group'),
                             'channel': T('频道', 'channel')}.get(kind, T('频道或群组', 'channel or group'))
                who = meta.get('title') or str(ident)
                if meta.get('username'):
                    who += f" (@{meta['username']})"
                title = T('新会话开始使用机器人', 'A new chat started using the bot')
                body = T(f'{kind_name}：{who}\nID：{ident}\n如果不认识，可以在管理台封禁或让机器人退出。',
                         f'{kind_name}: {who}\nID: {ident}\nIf you don\'t recognise it, block it or make the bot leave in the console.')
                body += link(f'chats?chat={subject}')
            elif event == 'test':
                title = T('测试通知', 'Test notification')
                body = T('通知渠道工作正常。', 'This notification channel works.')
            else:
                title, body = 'RSStT', f'{event} · {subject}'
        except Exception:
            title, body = 'RSStT', f'{event} · {subject}'
        return title, body

    async def send(self, kind, cfg, job):
        if self.offline:
            raise RuntimeError('Offline transport disabled')
        title, text = await self.compose(job)
        if kind == 'bot':
            from .. import env
            if not env.bot or not env.MANAGER:
                raise NotificationDeliveryError('Bot client unavailable')
            for manager in env.MANAGER:
                try:
                    await env.bot.send_message(manager, f'🔔 {title}\n\n{text}', link_preview=False)
                except Exception as error:
                    # e.g. the owner never pressed /start, so Telegram forbids the bot from writing first.
                    raise NotificationDeliveryError(f'Telegram rejected the message: {type(error).__name__}') from error
            return
        headers = cfg.get('headers', {})
        url = cfg.get('url')
        payload = dict(event=job['event'], title=title, body=text, event_id=str(job['id']))
        if kind == 'telegram':
            url = f"https://api.telegram.org/bot{cfg['token']}/sendMessage"
            payload = dict(chat_id=cfg['chat_id'], text=f'{title}\n{text}')
        elif kind == 'ntfy':
            payload = dict(topic=cfg['topic'], title=title, message=text)
            headers = {'Authorization': f"Bearer {cfg['token']}"} if cfg.get('token') else {}
        elif kind == 'bark':
            payload = dict(title=title, body=text)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), trust_env=False) as client:
            async with client.post(url, json=payload, headers=headers, allow_redirects=False) as response:
                if not 200 <= response.status < 300:
                    raise NotificationDeliveryError('HTTP response rejected', response.status)
                if kind in ('telegram', 'bark'):
                    raw = await response.content.read(65537)
                    if len(raw) > 65536:
                        raise NotificationDeliveryError('Response too large', response.status)
                    result = json.loads(raw)
                    if (kind == 'telegram' and result.get('ok') is not True) or (kind == 'bark' and result.get('code') != 200):
                        provider_code = result.get('error_code' if kind == 'telegram' else 'code')
                        raise NotificationDeliveryError('Provider response rejected', response.status, provider_code)
