"""Explicit route allowlists. Keep the legacy contract frozen when adding operations."""
from ..runtime_config import INTS

RUNTIME_KEYS = (set(INTS) - {'API_ID'}) | {
    'MULTIUSER', 'IPV6_PRIOR', 'TABLE_TO_IMAGE', 'TRAFFIC_SAVING', 'LAZY_MEDIA_VALIDATION'}

LEGACY_ROUTES = {
    ('GET', '/api/subscriptions/opml'): 'subscriptions:read',
    ('GET', '/api/feeds/{id}/recipients'): 'subscriptions:read',
    ('PUT', '/api/feeds/{id}/recipients'): 'subscriptions:write',
    ('GET', '/api/session'): 'subscriptions:read',
    ('GET', '/api/openapi.json'): 'subscriptions:read',
    ('GET', '/api/targets'): 'subscriptions:read',
    ('GET', '/api/subscriptions'): 'subscriptions:read',
    ('GET', '/api/targets/{id}/opml'): 'subscriptions:read',
    ('POST', '/api/subscriptions'): 'subscriptions:write',
    ('PATCH', '/api/subscriptions/{id}'): 'subscriptions:write',
    ('DELETE', '/api/subscriptions/{id}'): 'subscriptions:write',
    ('POST', '/api/subscriptions/batch'): 'subscriptions:write',
    ('POST', '/api/targets/{id}/opml'): 'subscriptions:write',
    ('POST', '/api/targets/{id}/refresh'): 'subscriptions:write',
}


ROUTES = {
    **LEGACY_ROUTES,
    ('GET', '/api/session'): '',
    ('GET', '/api/openapi.json'): '',
    ('GET', '/api/subscriptions/{id}'): 'subscriptions:read',
    ('DELETE', '/api/subscriptions/{id}'): 'subscriptions:delete',
    ('GET', '/api/targets'): 'targets:read',
    ('POST', '/api/targets'): 'targets:write',
    ('GET', '/api/targets/{id}/activity'): 'targets:read',
    ('PATCH', '/api/targets/{id}'): 'targets:write',
    ('POST', '/api/targets/{id}/refresh'): 'targets:write',
    ('PATCH', '/api/targets/{id}/role'): 'targets:ban',
    ('POST', '/api/targets/{id}/leave'): 'targets:leave',
    ('GET', '/api/subscriptions/{id}/articles'): 'articles:read',
    ('GET', '/api/diagnostics'): 'logs:read',
    ('GET', '/api/fetch-runs'): 'logs:read',
    ('GET', '/api/feeds/{id}/diagnostics'): 'logs:read',
    ('GET', '/api/feeds/{id}/fetch-runs'): 'logs:read',
    ('GET', '/api/status'): 'statistics:read',
    ('GET', '/api/dashboard'): 'statistics:read',
    ('GET', '/api/statistics'): 'statistics:read',
    ('GET', '/api/subscriptions/{id}/fetch-now'): 'fetch:run',
    ('POST', '/api/subscriptions/{id}/fetch-now'): 'fetch:run',
    ('POST', '/api/subscriptions/fetch-now/batch'): 'fetch:run',
    ('GET', '/api/fetch-jobs/{id}'): 'fetch:run',
    ('GET', '/api/fetch-batches/{id}'): 'fetch:run',
    ('GET', '/api/guard'): 'guard:read',
    ('GET', '/api/guard/feeds/{id}'): 'guard:read',
    ('PATCH', '/api/guard/feeds/{id}'): 'guard:write',
    ('GET', '/api/guard/runs/{id}'): 'guard:read',
    ('POST', '/api/guard/runs/{id}'): 'guard:write',
    ('GET', '/api/settings'): 'settings:read',
    ('PATCH', '/api/settings'): 'settings:write',
    ('GET', '/api/notifications'): 'notifications:read',
    ('PATCH', '/api/notifications'): 'notifications:write',
    ('GET', '/api/notifications/history'): 'notifications:read',
    ('POST', '/api/notifications/test'): 'notifications:test',
    ('GET', '/api/runtime-config'): 'runtime:read',
    ('PATCH', '/api/runtime-config'): 'runtime:write',
    ('POST', '/api/system/restart'): 'system:restart',
    ('GET', '/api/backups'): 'backups:read',
    ('POST', '/api/backups/export'): 'backups:export',
}
CAPABILITIES = (set(ROUTES.values()) - {''}) | {'recipients:replace', 'delivery:test', 'guard:replay'}
GLOBAL = {c for c in CAPABILITIES if c.split(':')[0] in
          {'statistics', 'notifications', 'settings', 'runtime', 'system', 'backups'}}
_observer = {'subscriptions:read', 'targets:read', 'logs:read', 'articles:read', 'statistics:read', 'guard:read'}
_assistant = _observer | {'subscriptions:write', 'guard:write', 'fetch:run',
                           'notifications:read', 'notifications:write', 'settings:read'}
PRESETS = {
    'observer': sorted(_observer),
    'subscriptions': ['subscriptions:read', 'subscriptions:write', 'targets:read'],
    'assistant': sorted(_assistant),
    'operations': sorted(_assistant | {'runtime:read', 'runtime:write', 'settings:write',
                                        'targets:write', 'backups:read'}),
    'full': sorted(CAPABILITIES),
}


def validate(capabilities, targets, feeds):
    from .service import Problem
    if (not isinstance(capabilities, list) or not capabilities or len(capabilities) > len(CAPABILITIES)
            or any(not isinstance(c, str) or c not in CAPABILITIES for c in capabilities)):
        raise Problem('请选择有效的 API 权限。')
    result = set(capabilities)
    for c in capabilities:
        if c.endswith(':write'):
            result.add(c.split(':')[0] + ':read')
    return sorted(result)


def deny_scope():
    from .service import Problem
    raise Problem('此操作超出令牌授权范围。', 403, code='SCOPE_DENIED')


async def check_shared(principal, feed_id):
    """Changes to one feed may affect paused subscriptions and future deliveries too."""
    from .. import db
    if principal.get('kind') != 'token':
        return
    feeds, targets = principal.get('feeds'), principal.get('targets')
    if feeds is not None and int(feed_id) not in feeds:
        deny_scope()
    if targets is not None and await db.Sub.filter(feed_id=feed_id).exclude(user_id__in=list(map(int, targets))).exists():
        deny_scope()


def require(principal, capability):
    from .service import Problem
    if principal.get('kind') != 'token' or not capability:
        return
    caps = principal.get('capabilities')
    if caps is None:
        # This branch is reachable only on the original allowlist.
        if capability == 'subscriptions:read' or principal.get('permission') == 'write' and capability in {
                'subscriptions:write', 'subscriptions:delete', 'recipients:replace'}:
            return
    elif capability in caps:
        return
    error = Problem(f'令牌缺少权限 {capability}。', 403,
                    code='INSUFFICIENT_PERMISSION' if caps is not None else 'FORBIDDEN')
    error.required_permission = capability
    raise error


def authorize_agent(request, principal):
    from .service import Problem
    resource = request.match_info.route.resource
    key = request.method, resource.canonical if resource else ''
    legacy = principal.get('capabilities') is None
    registry = LEGACY_ROUTES if legacy else ROUTES
    if key not in registry:
        error = Problem('连接授权不允许访问此操作。', 403, code='FORBIDDEN')
        if key in ROUTES:
            error.required_permission = ROUTES[key]
        raise error
    cap = registry[key]
    if not legacy and cap == 'fetch:run' and key[1] in ('/api/subscriptions/{id}/fetch-now', '/api/fetch-jobs/{id}'):
        if 'delivery:test' in principal['capabilities']:
            return
    if not legacy and key == ('POST', '/api/guard/runs/{id}') and 'guard:replay' in principal['capabilities']:
        return
    require(principal, cap)


def unrestricted(principal):
    return principal.get('targets') is None and principal.get('feeds') is None


async def authorize_action(request, principal, read_body):
    """Check operations sharing an HTTP route before audit discovery or mutations."""
    path = request.match_info.route.resource.canonical
    if principal.get('feeds') is not None:
        if ((path.startswith('/api/targets') and path != '/api/targets' and
             not (path.endswith('/opml') and request.method == 'GET')) or
                (request.method == 'POST' and path in ('/api/targets', '/api/subscriptions'))):
            deny_scope()
    if request.method == 'GET':
        return
    if path == '/api/subscriptions/batch':
        if (await read_body(request)).get('action') == 'delete':
            require(principal, 'subscriptions:delete')
    elif path == '/api/subscriptions/{id}/fetch-now':
        mode = (await read_body(request)).get('mode')
        require(principal, 'delivery:test' if mode == 'test_latest' else 'fetch:run')
    elif path == '/api/guard/runs/{id}':
        action = (await read_body(request)).get('action')
        require(principal, 'guard:replay' if action == 'replay' else 'guard:write')
    elif path == '/api/notifications':
        values = await read_body(request)
        policy = values.get('policy')
        if isinstance(policy, dict) and any(k.startswith('guard_') for k in policy):
            require(principal, 'guard:write')
            if not unrestricted(principal):
                deny_scope()
    elif path == '/api/backups/export' and not unrestricted(principal):
        deny_scope()


def channel_changes(values):
    """Never forward a stored credential/header to a new destination."""
    from .service import Problem
    channels = values.get('channels')
    if not isinstance(channels, dict):
        return
    for name, channel in channels.items():
        if not isinstance(channel, dict) or not (set(channel) - {'enabled'}):
            continue
        if name in ('webhook', 'bark'):
            if 'url' not in channel:
                raise Problem('修改通知渠道时请提供完整的推送地址。')
            channel.setdefault('headers', {})
        elif name == 'ntfy':
            if not {'url', 'topic'} <= channel.keys():
                raise Problem('请同时提供服务器和主题。')
            channel.setdefault('token', '')
        elif name == 'telegram' and not {'chat_id', 'token'} <= channel.keys():
            raise Problem('请同时提供机器人令牌和会话 ID。')
