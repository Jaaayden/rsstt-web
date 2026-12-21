"""Small additive store; never changes the upstream RSStT database schema."""
import asyncio
import hashlib
import ipaddress
import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

from . import statistics as aggregates


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def decode_scope(row):
    row['targets'] = json.loads(row['targets'])
    for key in ('capabilities', 'feeds'):
        if row[key] is not None:
            row[key] = json.loads(row[key])
    return row


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = asyncio.Lock()
        self.close_lock = asyncio.Lock()
        self.db = None
        self.backup_lock = None
        self.diagnostics = None
        self.articles = None

    async def open(self):
        try:
            return await self._open()
        except BaseException:
            await self.close()
            raise

    async def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        from .backups import InstanceLock
        self.backup_lock = InstanceLock(self.path)
        self.backup_lock.__enter__()
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            PRAGMA synchronous=NORMAL;
            PRAGMA cache_size=-4000;
            PRAGMA temp_store=MEMORY;
            PRAGMA wal_autocheckpoint=1000;
            PRAGMA busy_timeout=5000;
            CREATE TABLE IF NOT EXISTS feed_fetch_options (url TEXT PRIMARY KEY, user_agent TEXT NOT NULL);
            -- Proxy per feed URL: 'direct' or a proxy URL (may contain credentials, hence a sensitive backup component).
            CREATE TABLE IF NOT EXISTS feed_proxies (url TEXT PRIMARY KEY, proxy TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS targets (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, username TEXT,
                kind TEXT NOT NULL, membership TEXT NOT NULL, checked_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS credentials (
                id TEXT PRIMARY KEY, hash TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                kind TEXT NOT NULL, permission TEXT NOT NULL, targets TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS token_meta (
                id TEXT PRIMARY KEY REFERENCES credentials(id) ON DELETE CASCADE,
                description TEXT NOT NULL DEFAULT '', capabilities TEXT, feeds TEXT,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
                remind_days INTEGER NOT NULL DEFAULT 0 CHECK (remind_days BETWEEN 0 AND 30),
                reminded_for REAL, previous_hash TEXT UNIQUE, rotating_until REAL,
                last_used_at REAL, last_ip TEXT, request_count INTEGER NOT NULL DEFAULT 0,
                CHECK ((previous_hash IS NULL) = (rotating_until IS NULL))
            );
            CREATE TABLE IF NOT EXISTS token_events (
                id INTEGER PRIMARY KEY, token_id TEXT NOT NULL REFERENCES token_meta(id) ON DELETE CASCADE,
                at REAL NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL,
                status INTEGER NOT NULL, ip TEXT, object_id TEXT, code TEXT
            );
            CREATE INDEX IF NOT EXISTS token_events_recent ON token_events(token_id,id DESC);
            CREATE TABLE IF NOT EXISTS metrics (
                day TEXT PRIMARY KEY, fetched INTEGER NOT NULL DEFAULT 0,
                delivered INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
            );
        ''')
        # Only upgrade pre-existing read/write tokens once. Missing policy rows
        # must never turn a disabled or restricted token into a legacy grant.
        await self.db.execute("""INSERT OR IGNORE INTO token_meta(id)
            SELECT id FROM credentials WHERE kind='token' AND permission IN ('read','write')
            AND NOT EXISTS (SELECT 1 FROM meta WHERE key='token_meta_initialized')""")
        await self.db.execute("INSERT OR IGNORE INTO meta VALUES ('token_meta_initialized','1')")
        await self.db.execute('INSERT OR IGNORE INTO meta VALUES (?, ?)',
                              ('started_at', datetime.now(timezone.utc).isoformat()))
        await self.db.execute('INSERT OR IGNORE INTO meta VALUES (?, ?)', ('attention_threshold', '3'))
        await aggregates.initialize(self)
        await self.db.commit()
        from .diagnostics import initialize
        await initialize(self)
        from .articles import initialize as initialize_articles
        await initialize_articles(self)
        self.path.chmod(0o600)
        return self

    async def close(self):
        async with self.close_lock:
            await self._close()

    async def _close(self):
        if self.articles:
            from .articles import uninstall
            uninstall(self)
            await self.articles.close()
            self.articles = None
        if self.diagnostics:
            from .diagnostics import uninstall
            uninstall(self)
            await self.diagnostics.close()
            self.diagnostics = None
        if self.db:
            await self.db.close()
            self.db = None
        if self.backup_lock:
            self.backup_lock.__exit__()
            self.backup_lock = None

    async def rows(self, sql, args=()):
        async with self.lock:
            async with self.db.execute(sql, args) as cursor:
                return [dict(row) for row in await cursor.fetchall()]

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            try:
                yield self.db
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def execute(self, sql, args=()):
        async with self.transaction() as db:
            await db.execute(sql, args)

    async def settings(self):
        return {row['key']: row['value'] for row in await self.rows('SELECT * FROM meta')}

    async def set_setting(self, key, value):
        await self.execute('INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (key, str(value)))

    async def credential(self, secret):
        hashed, now = digest(secret), time.time()
        return await self._principal("(c.hash=? OR (c.kind='token' AND m.previous_hash=? AND m.rotating_until>?))",
                                     (hashed, hashed, now))

    async def refresh_principal(self, principal):
        """Re-evaluate a queued operation against the current grant, without storing its secret."""
        return await self._principal('c.id=? AND c.kind=?', (principal['id'], principal.get('kind', 'token')))

    async def _principal(self, condition, args):
        rows = await self.rows(f"""
            SELECT c.id,c.name,c.kind,c.permission,c.targets,c.created_at,c.expires_at,m.capabilities,m.feeds
            FROM credentials c LEFT JOIN token_meta m ON c.id=m.id
            WHERE c.expires_at>? AND (c.kind='session' OR m.enabled=1)
              AND {condition}
        """, (time.time(), *args))
        if len(rows) != 1:
            return None
        try:
            row = decode_scope(rows[0])
        except (ValueError, TypeError):
            return None
        if row['permission'] == 'custom':
            if not isinstance(row['capabilities'], list) or not row['capabilities']:
                return None
        elif row['capabilities'] is not None or row['feeds'] is not None:
            return None
        return row

    async def issue(self, name, kind='session', permission='admin', targets=None, days=1, *,
                    description='', capabilities=None, feeds=None, enabled=True, remind_days=0, expires_at=None):
        secret = ('rst_' if kind == 'token' else 'rss_') + secrets.token_urlsafe(32)
        ident = secrets.token_hex(8)
        now = time.time()
        if expires_at is None:
            expires_at = now + days * 86400
        if capabilities is not None:
            permission = 'custom'
        async with self.transaction() as db:
            await db.execute("DELETE FROM credentials WHERE kind='session' AND expires_at<=?", (now,))
            await db.execute('INSERT INTO credentials VALUES (?,?,?,?,?,?,?,?)',
                             (ident, digest(secret), name, kind, permission, json.dumps(targets), now, expires_at))
            if kind == 'token':
                await db.execute("""INSERT INTO token_meta(id,description,capabilities,feeds,enabled,remind_days)
                    VALUES (?,?,?,?,?,?)""", (ident, description, json.dumps(capabilities) if capabilities is not None else None,
                                             json.dumps(feeds) if feeds is not None else None, enabled, remind_days))
        return ident, secret

    async def tokens(self, ident=None):
        sql = """SELECT c.id,c.name,c.permission,c.targets,c.created_at,c.expires_at,
            m.description,m.capabilities,m.feeds,m.enabled,m.remind_days,m.last_ip,m.last_used_at,m.request_count,
            CASE WHEN m.rotating_until>? THEN m.rotating_until END AS rotating_until
            FROM credentials c JOIN token_meta m ON c.id=m.id WHERE c.kind='token'"""
        args = [time.time()]
        if ident is not None:
            sql += ' AND c.id=?'
            args.append(ident)
        items = await self.rows(sql + ' ORDER BY c.created_at DESC', args)
        for item in items:
            decode_scope(item)
            item['enabled'] = bool(item['enabled'])
        return items

    async def update_token(self, ident, *, name, permission, targets, expires_at, description,
                           capabilities, feeds, enabled, remind_days):
        targets = json.dumps(targets)
        capabilities = json.dumps(capabilities) if capabilities is not None else None
        feeds = json.dumps(feeds) if feeds is not None else None
        async with self.transaction() as db:
            # Grace only covers migration of the original grant. A disabled key
            # must not come back to life on re-enable or inherit new rights.
            await db.execute("""UPDATE token_meta SET previous_hash=NULL, rotating_until=NULL
                WHERE id=? AND previous_hash IS NOT NULL AND
                  (NOT ? OR capabilities IS NOT ? OR feeds IS NOT ? OR EXISTS (
                      SELECT 1 FROM credentials c WHERE c.id=token_meta.id
                      AND (c.permission IS NOT ? OR c.targets IS NOT ?)))""",
                (ident, enabled, capabilities, feeds, permission, targets))
            await db.execute("""UPDATE credentials SET name=?,permission=?,targets=?,expires_at=?
                WHERE id=? AND kind='token'""", (name, permission, targets, expires_at, ident))
            await db.execute("""UPDATE token_meta SET description=?,capabilities=?,feeds=?,enabled=?,remind_days=?,
                rotating_until=MIN(rotating_until,?) WHERE id=?""",
                (description, capabilities, feeds, enabled, remind_days, expires_at, ident))

    async def rotate_token(self, ident, grace):
        secret = 'rst_' + secrets.token_urlsafe(32)
        now = time.time()
        async with self.transaction() as db:
            await db.execute("""UPDATE token_meta SET
                previous_hash=CASE WHEN ? THEN (SELECT hash FROM credentials WHERE id=?) END,
                rotating_until=CASE WHEN ? THEN MIN(?,(SELECT expires_at FROM credentials WHERE id=?)) END
                WHERE id=?""", (grace, ident, grace, now + grace, ident, ident))
            await db.execute("UPDATE credentials SET hash=? WHERE kind='token' AND id=?", (digest(secret), ident))
        return secret

    async def token_event(self, principal, method, canonical, status, ip, object_id, code):
        """Retain only route templates, object/job IDs and safe response metadata."""
        ident, now = principal['id'], time.time()
        if not re.fullmatch(r'-?[0-9]{1,19}|[0-9a-f]{24}', str(object_id)):
            object_id = None
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', str(code)):
            code = None
        try:
            ip = str(ipaddress.ip_address(str(ip).split('%', 1)[0]))
        except ValueError:
            ip = None
        async with self.transaction() as db:
            cursor = await db.execute("""UPDATE token_meta SET last_used_at=?,last_ip=?,request_count=request_count+1
                WHERE id=?""", (now, ip, ident))
            # A long-running request may finish after its token has been revoked.
            if cursor.rowcount:
                await db.execute("""INSERT INTO token_events(token_id,at,method,path,status,ip,object_id,code)
                    VALUES (?,?,?,?,?,?,?,?)""", (ident, now, method, canonical, status, ip, object_id, code))
                await db.execute("""DELETE FROM token_events WHERE token_id=? AND id <
                    (SELECT id FROM token_events WHERE token_id=? ORDER BY id DESC LIMIT 1 OFFSET 199)""",
                    (ident, ident))
            await self._audit(ident, 'agent_request', f'{method} {canonical} {status}')

    async def target(self, ident, title, username, kind, membership):
        await self.execute('''INSERT INTO targets VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            title=excluded.title, username=excluded.username, kind=excluded.kind,
            membership=excluded.membership, checked_at=excluded.checked_at''',
                           (str(ident), title, username, kind, membership, datetime.now(timezone.utc).isoformat()))

    async def target_map(self, ids):
        if not ids:
            return {}
        placeholders = ','.join('?' for _ in ids)
        return {r['id']: r for r in await self.rows(f'SELECT * FROM targets WHERE id IN ({placeholders})', list(map(str, ids)))}

    async def departed_ids(self):
        return [int(row['id']) for row in await self.rows(
            "SELECT id FROM targets WHERE membership IN ('left','banned','disabled')")]

    async def audit(self, actor, action, detail):
        async with self.transaction():
            await self._audit(actor, action, detail)

    async def _audit(self, actor, action, detail):
        await self.db.execute('INSERT INTO activity (at,actor,action,detail) VALUES (?,?,?,?)',
                              (datetime.now(timezone.utc).isoformat(), actor, action, detail[:500]))
        await self.db.execute('DELETE FROM activity WHERE id NOT IN (SELECT id FROM activity ORDER BY id DESC LIMIT 200)')

    async def increment(self, fetched=0, delivered=0, failed=0, day=None, at=None):
        await aggregates.increment(self, fetched, delivered, failed, day, at)

    async def statistics_window(self, granularity='hour', start=None, end=None, unavailable=False):
        return await aggregates.query(self, granularity, start, end, unavailable)

    async def statistics(self):
        rows = await self.rows('SELECT * FROM metrics ORDER BY day')
        return {
            'totals': next((r for r in rows if r['day'] == 'total'), dict(fetched=0, delivered=0, failed=0)),
            'daily': [r for r in rows if r['day'] != 'total'],
        }
