"""Administrator-only API token issuance, scope changes and request history."""
import time

from aiohttp import web

from .. import db
from . import permissions
from .service import Problem, chat_id, integer


FIELDS = {'name', 'description', 'permission', 'capabilities', 'targets', 'all_targets',
          'feeds', 'enabled', 'days', 'expires_at', 'remind_days'}


async def grant(service, principal, values, current=None):
    """Resolve a partial update without widening either omitted scope."""
    if not values or set(values) - FIELDS:
        raise Problem('请提供有效的令牌设置。')
    data = {**(current or {}), **values}
    name, description = data.get('name'), data.get('description', '')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise Problem('令牌名称应为 1–80 个字符。')
    if not isinstance(description, str) or len(description) > 500:
        raise Problem('令牌描述最多 500 个字符。')
    enabled, remind_days = data.get('enabled', True), data.get('remind_days', 0)
    if type(enabled) is not bool or type(remind_days) is not int or not 0 <= remind_days <= 30:
        raise Problem('启用状态应为布尔值，提醒天数应为 0–30 的整数。')
    now = time.time()
    if 'expires_at' in values:
        expires_at = values['expires_at']
        if ('days' in values or type(expires_at) not in (float, int)
                or not now < expires_at <= now + 365 * 86400):
            raise Problem('请设置未来一年内的到期时间，或仅提供有效天数。')
    elif 'days' in values or current is None:
        expires_at = now + integer(values.get('days', 90), '有效天数', 1, 365) * 86400
    else:
        expires_at = current['expires_at']

    targets = data.get('targets')
    if 'all_targets' in values:
        if type(values['all_targets']) is not bool or values['all_targets'] != (values.get('targets') is None):
            raise Problem('全部会话开关与指定的会话范围不一致。')
        if values['all_targets']:
            targets = None
    elif current is None and 'targets' not in values:
        raise Problem('请选择至少一个会话，或明确允许全部会话。')
    if targets is not None and 'targets' in values:
        if (not isinstance(targets, list) or not 1 <= len(targets) <= 100
                or any(len(str(value)) > 20 for value in targets)):
            raise Problem('请指定 1–100 个会话。')
        targets = list(dict.fromkeys(str(chat_id(value)) for value in targets))
        for ident in targets:
            await service.user(ident, principal)
    feeds = data.get('feeds')
    if feeds is not None and 'feeds' in values:
        if (not isinstance(feeds, list) or not 1 <= len(feeds) <= 100
                or any(type(i) is not int or not 1 <= i < 2**31 for i in feeds)):
            raise Problem('请指定 1–100 个有效的订阅源 ID。')
        feeds = list(dict.fromkeys(feeds))
        if await db.Feed.filter(id__in=feeds).count() != len(feeds):
            raise Problem('找不到指定的订阅源。', 404)

    permission, capabilities = data.get('permission'), data.get('capabilities')
    if 'capabilities' in values or capabilities is not None:
        if 'permission' in values and values['permission'] != 'custom':
            raise Problem('不能同时指定兼容权限与细粒度权限。')
        capabilities = permissions.validate(capabilities, targets, feeds)
        permission = 'custom'
    elif permission not in ('read', 'write') or feeds is not None:
        raise Problem('请选择有效的 API 权限。限制订阅源时需要细粒度权限。')
    return dict(name=name.strip(), description=description.strip(), enabled=enabled, remind_days=remind_days,
                permission=permission, capabilities=capabilities, targets=targets, feeds=feeds, expires_at=expires_at)


def install(routes, service, admin, body):
    store = service.store

    async def find(ident):
        rows = await store.tokens(ident)
        if not rows:
            raise Problem('找不到这个令牌。', 404)
        return rows[0]

    async def check_limit():
        count = await store.rows("SELECT count(*) AS n FROM credentials WHERE kind='token' AND expires_at>?",
                                 (time.time(),))
        if count[0]['n'] >= 100:
            raise Problem('最多保留 100 个未过期的令牌。')

    async def record(ident, action, message):
        # A user may paste a secret or a private URL as the name/description.
        await store.audit('管理员', message, ident)
        store.diagnostics.emit('system', 'info', f'auth.token_{action}', message + '。')

    @routes.get('/api/tokens')
    async def tokens(request):
        admin(request)
        return web.json_response(dict(items=await store.tokens(), presets=permissions.PRESETS,
                                      capabilities=sorted(permissions.CAPABILITIES),
                                      global_capabilities=sorted(permissions.GLOBAL)))

    @routes.post('/api/tokens')
    async def issue(request):
        admin(request)
        values = await body(request)
        async with service.mutation:
            await check_limit()
            settings = await grant(service, request['principal'], values)
            ident, secret = await store.issue(kind='token', **settings)
        await record(ident, 'issued', 'API 访问令牌已创建')
        return web.json_response({'id': ident, 'token': secret}, status=201)

    @routes.patch('/api/tokens/{id}')
    async def update(request):
        admin(request)
        ident, values = request.match_info['id'], await body(request)
        async with service.mutation:
            current = await find(ident)
            settings = await grant(service, request['principal'], values, current)
            if current['expires_at'] <= time.time() < settings['expires_at']:
                await check_limit()
            await store.update_token(ident, **settings)
        await record(ident, 'updated', 'API 访问令牌设置已更新')
        return web.json_response({'ok': True})

    @routes.post('/api/tokens/{id}/rotate')
    async def rotate(request):
        admin(request)
        ident, values = request.match_info['id'], await body(request)
        grace = values.get('grace_seconds', 0)
        if set(values) - {'grace_seconds'} or type(grace) is not int or grace not in (0, 3600, 86400):
            raise Problem('旧令牌宽限期应为 0、3600 或 86400 秒。')
        async with service.mutation:
            current = await find(ident)
            if not current['enabled'] or current['expires_at'] <= time.time():
                raise Problem('只能轮换已启用且未过期的令牌。', 409)
            secret = await store.rotate_token(ident, grace)
        await record(ident, 'rotated', 'API 访问令牌已轮换')
        return web.json_response({'id': ident, 'token': secret})

    @routes.delete('/api/tokens/{id}')
    async def revoke(request):
        admin(request)
        ident = request.match_info['id']
        async with service.mutation:
            await find(ident)
            await store.execute("DELETE FROM credentials WHERE id=? AND kind='token'", (ident,))
        await record(ident, 'revoked', 'API 访问令牌已撤销')
        return web.json_response({'ok': True})

    @routes.get('/api/tokens/{id}/logs')
    async def logs(request):
        admin(request)
        ident = request.match_info['id']
        await find(ident)
        items = await store.rows("""SELECT at,method,path,object_id,status,ip,code FROM token_events
            WHERE token_id=? ORDER BY id DESC LIMIT 200""", (ident,))
        return web.json_response({'items': items})
