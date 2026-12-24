"""OpenAPI contract for the installed Agent routes, using the authorization registry."""
from copy import deepcopy

from .permissions import (CAPABILITIES, GLOBAL, LEGACY_ROUTES, ROUTES as AGENT_ROUTES,
                          RUNTIME_KEYS, authorize_agent)
from .version import WEB_VERSION

__all__ = ['AGENT_ROUTES', 'authorize_agent', 'openapi']


def obj(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required)}


def array(items, **limits):
    return {'type': 'array', 'items': items, **limits}


def ref(name):
    return {'$ref': '#/components/schemas/' + name}


STRING = {'type': 'string'}
NULLABLE_STRING = {'type': ['string', 'null']}
INTEGER = {'type': 'integer'}
ID = {'type': 'integer', 'minimum': 1}
BOOLEAN = {'type': 'boolean'}
OBJECT = {'type': 'object'}
CONFIRM = {'const': True}
CHAT_ID = {'type': 'string', 'pattern': r'^-?\d+$', 'description': 'Telegram ID, encoded as string'}
SCHEMAS = {
    'Error': obj({'error': STRING, 'code': STRING,
                  'required_permission': {**STRING, 'description': 'Missing capability, when applicable.'}}, ('error', 'code')),
    'Ok': obj({'ok': BOOLEAN}, ('ok',)),
    'Target': obj({'id': CHAT_ID, 'title': STRING, 'kind': STRING, 'membership': STRING,
                   'state': INTEGER, 'subscriptions': INTEGER, 'active_subscriptions': INTEGER, 'attention': INTEGER, 'options': {'type': 'object'}},
                  ('id', 'title', 'kind', 'membership', 'state', 'subscriptions', 'attention', 'options')),
    'Subscription': obj({'id': INTEGER, 'feed_id': INTEGER, 'target': CHAT_ID, 'target_title': STRING,
                         'title': STRING, 'custom_title': {'type': ['string', 'null']}, 'url': STRING,
                         'state': {'enum': [0, 1]}, 'tags': {'type': ['string', 'null']}, 'errors': INTEGER,
                         'feed_state': INTEGER, 'updated_at': STRING, 'next_check': {'type': ['string', 'null']},
                         'effective_interval': INTEGER, 'options': {'type': 'object'}},
                        ('id', 'target', 'title', 'url', 'state', 'errors', 'options')),
    'Session': obj({'name': STRING, 'permission': {'enum': ['read', 'write', 'custom', 'admin']},
                    'targets': {'oneOf': [array(CHAT_ID), {'type': 'null'}], 'description': 'Allowed chats. null includes all chats.'},
                    'feeds': {'oneOf': [array(ID), {'type': 'null'}], 'description': 'Allowed feed IDs. null includes all feeds.'},
                    'demo': BOOLEAN,
                    'account_type': {'enum': ['agent', 'preview_admin', 'console_admin']},
                    'expires_at': {'type': 'number', 'description': 'Unix seconds'}, 'capabilities': array(STRING),
                    'version': {**STRING, 'description': 'RSStT Web release'}, 'build': {'type': ['string', 'null'], 'description': 'Commit of this build, when known'}},
                   ('name', 'permission', 'targets', 'feeds', 'demo', 'account_type', 'expires_at', 'capabilities')),
    'Recipients': obj({'feed_id': INTEGER, 'scope': {'enum': ['all', 'authorized_targets']},
                       'items': {**array(ref('Subscription')), 'description': 'Editable recipients only. Blocked and departed chats are omitted; replacement preserves their existing subscriptions.'}}, ('feed_id', 'scope', 'items')),
    'AddResults': obj({'results': array(obj({'url': STRING, 'status': {'enum': ['created', 'existing', 'failed']},
                                           'message': STRING, 'id': INTEGER}, ('url', 'status')))}, ('results',)),
    'BatchResults': obj({'results': array(obj({'id': INTEGER, 'ok': BOOLEAN, 'error': STRING, 'code': {'type': ['string', 'null']}, 'status': INTEGER,
                                              'applied': {**array({'enum': ['subscription', 'fetch_options', 'recipients']}), 'description': 'Only for action=settings: the groups that were saved'}},
                                             ('id', 'ok')))}, ('results',)),
}


def page(item):
    return obj({'items': array(item), 'total': INTEGER, 'page': INTEGER, 'size': INTEGER},
               ('items', 'total', 'page', 'size'))


SCHEMAS.update(TargetPage=page(ref('Target')), SubscriptionPage=page(ref('Subscription')))
FETCH_MODE = {'enum': ['updates', 'test_latest']}
JOB_ID = {'type': 'string', 'pattern': r'^[0-9a-f]{24}$'}
EXTENDED_SCHEMAS = {
    'ChatActivity': page(obj({'id': INTEGER, 'action': STRING}, ('id', 'action'))),
    'ArticleHistory': obj({'items': array(obj({'id': STRING, 'title': STRING, 'link': NULLABLE_STRING,
                                             'summary': STRING, 'status': STRING, 'detail': STRING,
                                             'published_at': NULLABLE_STRING, 'fetched_at': STRING,
                                             'last_attempt_at': NULLABLE_STRING, 'last_sent_at': NULLABLE_STRING,
                                             'last_attempt_status': NULLABLE_STRING, 'source': NULLABLE_STRING})),
                           'feed': OBJECT, 'target': OBJECT, 'subscription_id': STRING, 'retention': OBJECT,
                           'degraded': BOOLEAN, 'dropped': INTEGER, 'pending': INTEGER,
                           'started_at': NULLABLE_STRING}, ('items', 'feed', 'target', 'subscription_id')),
    'Diagnostics': page(obj({'id': INTEGER, 'category': STRING, 'level': STRING, 'at': STRING, 'code': STRING,
                             'message': STRING, 'detail': STRING, 'context': OBJECT,
                             'feed_id': NULLABLE_STRING, 'target_id': NULLABLE_STRING})),
    'FetchRuns': page(obj({'id': INTEGER, 'feed_id': STRING, 'status': STRING, 'manual': BOOLEAN,
                           'count': INTEGER, 'at': STRING, 'last_at': STRING,
                           'http_status': {'type': ['integer', 'null']}, 'detail': STRING,
                           'entries': {'type': ['integer', 'null']}, 'new_entries': INTEGER,
                           'duration_ms': {'type': ['integer', 'null']}, 'duration_min': INTEGER,
                           'duration_max': INTEGER})),
    'Status': obj({'bot': OBJECT, 'attention': INTEGER, 'uptime_seconds': INTEGER}),
    'Dashboard': obj({'counts': OBJECT, 'usage': OBJECT, 'statistics': OBJECT, 'threshold': INTEGER, 'started_at': STRING}),
    'Statistics': obj({'available': BOOLEAN, 'timezone': STRING, 'granularity': {'enum': ['hour', 'day']},
                       'start': STRING, 'end': STRING, 'totals': OBJECT, 'buckets': array(OBJECT)}, ('available', 'buckets')),
    'FetchOptions': obj({'available': BOOLEAN, 'modes': array(FETCH_MODE), 'feed_id': STRING, 'target_id': CHAT_ID,
                         'simulated': BOOLEAN, 'affected_recipients': INTEGER,
                         'reason': NULLABLE_STRING, 'code': NULLABLE_STRING}),
    'FetchJob': obj({'id': JOB_ID, 'status': STRING, 'mode': FETCH_MODE, 'feed_id': STRING, 'subscription_id': STRING,
                     'target_id': CHAT_ID, 'affected_recipients': INTEGER, 'simulated': BOOLEAN,
                     'result': {'type': ['object', 'null']}, 'error': {'type': ['string', 'null']},
                     'code': {'type': ['string', 'null']}}, ('id', 'status')),
    'FetchBatch': obj({'id': JOB_ID, 'status': STRING, 'total': INTEGER, 'counts': OBJECT,
                       'items': array(obj({'subscription_id': STRING, 'feed_id': STRING, 'status': STRING,
                                           'error': NULLABLE_STRING, 'code': NULLABLE_STRING,
                                           'new_entries': {'type': ['integer', 'null']}}))}, ('id', 'status', 'items')),
    'GuardHistory': obj({'items': array(obj({'id': ID, 'feed': ID, 'at': {'type': 'number'},
                                            'total': INTEGER, 'blocked': INTEGER, 'reason': STRING, 'name': STRING})),
                         'more': BOOLEAN, 'active': array(obj({'feed': ID, 'until_at': {'type': 'number'}, 'name': STRING}))},
                        ('items', 'more', 'active')),
    'GuardRules': obj({'mode': {'enum': ['inherit', 'off', 'custom']}, 'enabled': BOOLEAN,
                       'until': {'type': 'number'}, 'values': OBJECT}),
    'GuardReview': obj({'items': array(obj({'id': ID, 'sub': ID, 'title': STRING, 'target': CHAT_ID,
                                           'status': STRING, 'chat': STRING, 'published': NULLABLE_STRING})),
                        'offline': BOOLEAN}, ('items',)),
    'Settings': obj({'options': OBJECT, 'console': OBJECT, 'version': STRING, 'build': NULLABLE_STRING,
                     'upstream_version': STRING, 'bot': OBJECT, 'origin': STRING, 'demo': BOOLEAN,
                     'database': STRING, 'restart': OBJECT}),
    'Runtime': obj({'items': array(obj({'key': {'enum': sorted(RUNTIME_KEYS)}, 'configured': BOOLEAN,
                                      'pending_restart': BOOLEAN, 'sensitive': {'const': False},
                                      'type': {'enum': ['boolean', 'integer']},
                                      'value': {'type': ['integer', 'boolean', 'null']},
                                      'current': {'type': ['integer', 'boolean', 'null']},
                                      'default': {'type': ['integer', 'boolean', 'null']},
                                      'effective_value': NULLABLE_STRING,
                                      'source': STRING, 'current_source': STRING})),
                    'pending_restart': BOOLEAN, 'deployment_only': array(STRING)}, ('items', 'pending_restart')),
    'Notifications': obj({'policy': OBJECT, 'channels': {'type': 'object', 'additionalProperties':
                          obj({'enabled': BOOLEAN, 'configured': BOOLEAN}, ('enabled', 'configured'))},
                          'offline': BOOLEAN, 'degraded': BOOLEAN}),
    'NotificationHistory': obj({'items': array(obj({'channel': STRING, 'event': STRING, 'status': STRING}))}, ('items',)),
    'NotificationTest': obj({'ok': BOOLEAN, 'simulated': BOOLEAN, 'message': STRING}, ('ok', 'simulated')),
    'BackupInfo': obj({'format_version': INTEGER, 'max_bytes': INTEGER, 'sqlite': BOOLEAN, 'components': OBJECT,
                       'restore_supported': {'const': False}, 'mode': STRING, 'restore': OBJECT,
                       'never_included': array(STRING)}),
    'BackupExport': obj({'manifest': OBJECT, 'data': OBJECT}, ('manifest', 'data')),
}

BODY_SCHEMAS = {
    ('POST', '/api/subscriptions'): obj({'target': CHAT_ID, 'urls': array(STRING, minItems=1, maxItems=100)}, ('target', 'urls')),
    ('POST', '/api/subscriptions/batch'): obj({'ids': array(INTEGER, minItems=1, maxItems=100), 'action': {'enum': ['pause', 'resume', 'delete', 'interval', 'settings']},
                                                  'interval': {'type': ['integer', 'null'], 'minimum': 1, 'maximum': 32767, 'description': 'Only for action=interval; null inherits defaults'},
                                                  'changes': {'type': 'object', 'description': 'Only for action=settings; filled in by openapi()'}}, ('ids', 'action')),
    ('POST', '/api/targets/{id}/opml'): obj({'opml': {'type': 'string', 'maxLength': 524288}}, ('opml',)),
    ('PUT', '/api/feeds/{id}/recipients'): obj({'mode': {'enum': ['append', 'replace']}, 'targets': array(CHAT_ID, maxItems=100)}, ('mode', 'targets')),
    ('PATCH', '/api/subscriptions/{id}'): obj({'state': {'enum': [0, 1]}, 'title': {'type': ['string', 'null']},
                                             'tags': {'type': ['string', 'null']}, 'interval': {'type': ['integer', 'null']}}),
    ('POST', '/api/targets'): obj({'id': CHAT_ID}, ('id',)),
    ('PATCH', '/api/targets/{id}/role'): obj({'role': {'const': 'banned'}}, ('role',)),
    ('POST', '/api/targets/{id}/leave'): obj({'confirm': {**CHAT_ID, 'description': 'Repeat the chat ID in the path.'}}, ('confirm',)),
    ('POST', '/api/subscriptions/{id}/fetch-now'): obj({'mode': FETCH_MODE, 'confirm': CONFIRM}, ('mode', 'confirm')),
    ('POST', '/api/subscriptions/fetch-now/batch'): obj({'ids': array(ID, minItems=1, maxItems=100),
                                                       'confirm': CONFIRM}, ('ids', 'confirm')),
    ('POST', '/api/guard/runs/{id}'): {
        **obj({'action': {'enum': ['ignore', 'replay']}, 'sub': ID, 'post': ID, 'confirm': CONFIRM}, ('action', 'sub', 'confirm')),
        'if': {'properties': {'action': {'const': 'replay'}}, 'required': ['action']}, 'then': {'required': ['post']}},
    ('PATCH', '/api/settings'): obj({
        'default_interval': {**ID, 'maximum': 32767}, 'minimal_interval': {**ID, 'maximum': 32767},
        'user_sub_limit': {**INTEGER, 'minimum': -1, 'maximum': 32767},
        'channel_or_group_sub_limit': {**INTEGER, 'minimum': -1, 'maximum': 32767},
        'sub_limit_reached_message': {**STRING, 'maxLength': 2000}, 'attention_threshold': {**ID, 'maximum': 100},
        'fetch_run_rows': {**INTEGER, 'minimum': 5, 'maximum': 200}}),
    ('POST', '/api/system/restart'): obj({'confirm': CONFIRM}, ('confirm',)),
    ('POST', '/api/notifications/test'): obj({'channel': {'enum': ['bot', 'bark', 'telegram', 'ntfy', 'webhook']}}, ('channel',)),
    ('POST', '/api/backups/export'): {**obj({}), 'additionalProperties': False,
                                     'description': 'Send {}. Agent exports exclude optional sensitive components.'},
}

RESPONSE_SCHEMAS = {
    ('GET', '/api/session'): 'Session',
    ('GET', '/api/targets'): 'TargetPage',
    ('POST', '/api/targets'): 'Target',
    ('GET', '/api/targets/{id}/activity'): 'ChatActivity',
    ('PATCH', '/api/targets/{id}'): 'Target',
    ('POST', '/api/targets/{id}/refresh'): 'Target',
    ('PATCH', '/api/targets/{id}/role'): 'Target',
    ('POST', '/api/targets/{id}/opml'): 'AddResults',
    ('GET', '/api/subscriptions'): 'SubscriptionPage',
    ('POST', '/api/subscriptions'): 'AddResults',
    ('GET', '/api/subscriptions/{id}'): 'Subscription',
    ('PATCH', '/api/subscriptions/{id}'): 'Subscription',
    ('POST', '/api/subscriptions/batch'): 'BatchResults',
    ('GET', '/api/feeds/{id}/recipients'): 'Recipients',
    ('PUT', '/api/feeds/{id}/recipients'): 'Recipients',
    ('GET', '/api/subscriptions/{id}/articles'): 'ArticleHistory',
    ('GET', '/api/diagnostics'): 'Diagnostics',
    ('GET', '/api/feeds/{id}/diagnostics'): 'Diagnostics',
    ('GET', '/api/fetch-runs'): 'FetchRuns',
    ('GET', '/api/feeds/{id}/fetch-runs'): 'FetchRuns',
    ('GET', '/api/status'): 'Status',
    ('GET', '/api/dashboard'): 'Dashboard',
    ('GET', '/api/statistics'): 'Statistics',
    ('GET', '/api/subscriptions/{id}/fetch-now'): 'FetchOptions',
    ('POST', '/api/subscriptions/{id}/fetch-now'): 'FetchJob',
    ('POST', '/api/subscriptions/fetch-now/batch'): 'FetchBatch',
    ('GET', '/api/fetch-jobs/{id}'): 'FetchJob',
    ('GET', '/api/fetch-batches/{id}'): 'FetchBatch',
    ('GET', '/api/guard'): 'GuardHistory',
    ('GET', '/api/guard/feeds/{id}'): 'GuardRules',
    ('PATCH', '/api/guard/feeds/{id}'): 'GuardRules',
    ('GET', '/api/guard/runs/{id}'): 'GuardReview',
    ('GET', '/api/settings'): 'Settings',
    ('GET', '/api/runtime-config'): 'Runtime',
    ('PATCH', '/api/runtime-config'): 'Runtime',
    ('GET', '/api/notifications'): 'Notifications',
    ('PATCH', '/api/notifications'): 'Notifications',
    ('GET', '/api/notifications/history'): 'NotificationHistory',
    ('POST', '/api/notifications/test'): 'NotificationTest',
    ('GET', '/api/backups'): 'BackupInfo',
    ('POST', '/api/backups/export'): 'BackupExport',
}

SUCCESS_STATUS = {
    ('POST', '/api/targets'): '201',
    ('POST', '/api/subscriptions/{id}/fetch-now'): '202',
    ('POST', '/api/subscriptions/fetch-now/batch'): '202',
    ('POST', '/api/system/restart'): '202',
}

# The route capability is checked first. Some routes also admit a second capability,
# and certain request bodies require an additional (or mode-specific) grant.
ALTERNATIVES = {
    ('GET', '/api/subscriptions/{id}/fetch-now'): ['delivery:test'],
    ('POST', '/api/subscriptions/{id}/fetch-now'): ['delivery:test'],
    ('GET', '/api/fetch-jobs/{id}'): ['delivery:test'],
    ('POST', '/api/guard/runs/{id}'): ['guard:replay'],
}

CONDITIONAL_CAPABILITIES = {
    ('PUT', '/api/feeds/{id}/recipients'): [
        {'when': obj({'mode': {'const': 'replace'}}, ('mode',)), 'capabilities': ['recipients:replace']},
    ],
    ('POST', '/api/subscriptions/batch'): [
        {'when': obj({'action': {'const': 'delete'}}, ('action',)), 'capabilities': ['subscriptions:delete']},
        {'when': obj({'action': {'const': 'settings'},
                      'changes': obj({'remove_recipients': {'type': 'array', 'minItems': 1}}, ('remove_recipients',))},
                     ('action', 'changes')), 'capabilities': ['subscriptions:delete', 'recipients:replace']},
    ],
    ('POST', '/api/subscriptions/{id}/fetch-now'): [
        {'when': obj({'mode': {'const': mode}}, ('mode',)), 'capabilities': [capability]}
        for mode, capability in (('updates', 'fetch:run'), ('test_latest', 'delivery:test'))
    ],
    ('POST', '/api/guard/runs/{id}'): [
        {'when': obj({'action': {'const': action}}, ('action',)), 'capabilities': [capability]}
        for action, capability in (('ignore', 'guard:write'), ('replay', 'guard:replay'))
    ],
}

OPERATION_DESCRIPTIONS = {
    ('GET', '/api/session'): 'Discover the authenticated token’s effective capabilities, chat/feed scope and expiry.',
    ('GET', '/api/openapi.json'): 'The installed Agent API and its permission requirements. Check /api/session for the current token’s grant.',
    ('POST', '/api/targets'): 'Register a chat. Requires access to the chat and no feed restriction.',
    ('PATCH', '/api/targets/{id}'): 'Update chat defaults. Feed-restricted tokens cannot change a chat.',
    ('PATCH', '/api/targets/{id}/role'): 'Ban an authorized chat. Administrative roles cannot be granted here.',
    ('POST', '/api/targets/{id}/leave'): 'Leave the chat and pause its subscriptions. Repeat its Telegram ID in confirm.',
    ('POST', '/api/subscriptions'): 'Add RSS subscriptions to an authorized chat. Requires an unrestricted feed scope.',
    ('POST', '/api/targets/{id}/opml'): 'Import RSS subscriptions into an authorized chat. Requires an unrestricted feed scope.',
    ('PATCH', '/api/subscriptions/{id}'): 'Update an authorized subscription using the documented subscription options.',
    ('POST', '/api/subscriptions/batch'): 'Update a selection of authorized subscriptions. Every result reports its own outcome.',
    ('POST', '/api/subscriptions/{id}/fetch-now'): 'Confirm the delivery range. updates uses the shared feed; all its recipients must be in scope. test_latest sends a test to the selected chat only.',
    ('POST', '/api/subscriptions/fetch-now/batch'): 'Queue confirmed shared-feed updates, once per feed. All affected recipients must be in scope.',
    ('PATCH', '/api/guard/feeds/{id}'): 'Edit shared-feed protection rules or release a hold. Every recipient of the feed must be in scope.',
    ('POST', '/api/guard/runs/{id}'): 'Ignore a reviewed subscription or replay one pending article to its original authorized recipient. A replay requires explicit confirmation.',
    ('PATCH', '/api/runtime-config'): 'Update allowed non-sensitive overrides. null restores the deployment/default value. Applies after restart.',
    ('PATCH', '/api/notifications'): 'Update policy or channels. Channel configuration is write-only; changing a destination requires new connection details. Shared guard policy requires guard:write and unrestricted scopes.',
    ('POST', '/api/notifications/test'): 'Send a test to an enabled notification channel.',
    ('POST', '/api/system/restart'): 'Request a graceful restart. The service may be temporarily unavailable.',
    ('POST', '/api/backups/export'): 'Download all-instance backup data. Requires unrestricted chat and feed scopes; sensitive optional components are excluded.',
}


def query_parameters(path):
    fields = {}
    if path in ('/api/targets', '/api/subscriptions', '/api/targets/{id}/activity', '/api/guard') or path.endswith(('/diagnostics', '/fetch-runs')):
        fields['page'] = {**ID, 'maximum': 100000, 'default': 1}
        if path != '/api/guard':
            fields['size'] = {**ID, 'maximum': 100, 'default': 30 if path.endswith(('/diagnostics', '/fetch-runs')) else 20}
    if path.endswith(('/diagnostics', '/fetch-runs')):
        if '{id}' not in path:
            fields['feed_id'] = ID
        if path.endswith('/diagnostics'):
            fields.update(category={'enum': ['fetch', 'delivery', 'notification', 'system']},
                          level={'enum': ['info', 'warning', 'error']}, target_id=CHAT_ID)
        else:
            fields['status'] = {'enum': ['ok', 'failed', 'updated']}
    if path == '/api/statistics':
        fields['granularity'] = {'enum': ['hour', 'day'], 'default': 'hour'}
        for name in ('start', 'end'):
            fields[name] = {**STRING, 'format': 'date-time', 'description': 'Align to the UTC bucket boundary. End is exclusive.'}
    if path in ('/api/targets', '/api/subscriptions', '/api/subscriptions/opml'):
        fields['q'] = {'type': 'string', 'maxLength': 200}
        if path == '/api/targets':
            fields['kind'] = {'enum': ['private', 'channel', 'group', 'unknown']}
            fields['include_departed'] = {'type': 'boolean', 'default': False,
                                          'description': 'Include retained records of chats the bot has left or been removed from. Default excludes them before pagination.'}
            fields['visibility'] = {'enum': ['all', 'unbanned', 'active', 'inactive', 'banned'], 'default': 'all',
                                    'description': 'Active: unbanned chat with an enabled subscription to an enabled feed. Inactive: unbanned chat without one. Applied before pagination; omitted means all authorized chats except departed chats.'}
        else:
            fields.update(target={**CHAT_ID, 'description': 'Explicit chat scope permits inspecting retained blocked or departed subscriptions. Without target they are excluded.'}, state={'enum': ['0', '1']}, attention={'enum': ['0', '1']})
        if path == '/api/subscriptions/opml':
            fields['ids'] = {'type': 'string', 'pattern': r'^\d+(,\d+){0,99}$', 'description': 'Up to 100 subscription IDs; intersects other filters. Pagination is ignored.'}
    return [{'name': name, 'in': 'query', 'required': False, 'schema': schema} for name, schema in fields.items()]


def response_schema(method, path):
    return OBJECT if path == '/api/openapi.json' else ref(RESPONSE_SCHEMAS.get((method, path), 'Ok'))


def extended_bodies(body_schemas, options):
    from ..i18n import ALL_LANGUAGES
    from ..runtime_config import INTS
    from .delivery_guard import RANGES
    from .notifications import KINDS

    target = {
        **{name: {'enum': list(values)} for name, values in options.items()},
        'interval': {'type': ['integer', 'null'], 'minimum': 1, 'maximum': 32767},
        'length_limit': {'type': 'integer', 'minimum': 0, 'maximum': 4096},
        'sub_limit': {'type': ['integer', 'null'], 'minimum': -1, 'maximum': 32767},
        'lang': {'enum': [*ALL_LANGUAGES, 'null']},
    }
    body_schemas['PATCH', '/api/targets/{id}'] = {**obj(target), 'minProperties': 1, 'additionalProperties': False}
    runtime = {
        key: {'type': ['integer', 'null'], 'minimum': INTS[key][0], 'maximum': INTS[key][1]}
        if key in INTS else {'type': ['boolean', 'null']}
        for key in sorted(RUNTIME_KEYS)
    }
    body_schemas['PATCH', '/api/runtime-config'] = {
        **obj(runtime), 'minProperties': 1, 'additionalProperties': False,
        'description': 'Only these non-sensitive settings are permitted. null removes an override.',
    }

    guard = {key: {'type': 'integer', 'minimum': low, 'maximum': high} for key, (low, high) in RANGES.items()}
    body_schemas['PATCH', '/api/guard/feeds/{id}'] = {'oneOf': [
        {**obj({'action': {'const': 'release'}}, ('action',)), 'additionalProperties': False},
        {**obj({'mode': {'enum': ['inherit', 'off', 'custom']}, **guard}, ('mode',)), 'additionalProperties': False},
    ]}
    policy = {**guard, 'guard_enabled': BOOLEAN, 'enabled': BOOLEAN, 'new_users': BOOLEAN, 'notify_recovery': BOOLEAN,
              'threshold': {'type': 'integer', 'minimum': 1, 'maximum': 100},
              'cooldown': {'type': 'integer', 'minimum': 1, 'maximum': 604800},
              'digest_window': {'oneOf': [{'const': 0}, {'type': 'integer', 'minimum': 60, 'maximum': 86400}]}}
    secret = {'type': 'string', 'writeOnly': True, 'maxLength': 2048}
    webhook = {'url': secret,
               'headers': {'type': 'object', 'writeOnly': True, 'maxProperties': 10,
                           'additionalProperties': {'type': 'string', 'maxLength': 1024}}}
    channel_fields = {
        'bot': ({}, []),
        'bark': (webhook, ['url']),
        'webhook': (webhook, ['url']),
        'ntfy': ({'url': secret, 'topic': {'type': 'string', 'pattern': '^[-_A-Za-z0-9]{1,64}$'},
                  'token': {'type': 'string', 'writeOnly': True, 'maxLength': 256}}, ['url', 'topic']),
        'telegram': ({'token': {**secret, 'pattern': r'^\d{1,20}:[A-Za-z0-9_-]{20,100}$'},
                      'chat_id': {'type': 'string', 'pattern': r'^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,64})$'}},
                     ['token', 'chat_id']),
    }
    channels = {}
    for name, (fields, required) in channel_fields.items():
        choices = [{'type': 'null'}, {**obj({'enabled': BOOLEAN}), 'additionalProperties': False}]
        if fields:
            choices.append({**obj({'enabled': BOOLEAN, **fields}, required), 'additionalProperties': False})
        channels[name] = {'oneOf': choices,
                          'description': 'null removes a channel; enabled toggles an existing channel. Supply full connection details when changing its destination.'}
    body_schemas['PATCH', '/api/notifications'] = {
        **obj({'policy': {**obj(policy), 'additionalProperties': False},
               'channels': {**obj(channels), 'additionalProperties': False}}),
        'additionalProperties': False,
    }
    body_schemas['POST', '/api/notifications/test']['properties']['channel']['enum'] = list(KINDS)


def openapi(router, legacy=False):
    """Advertise only capabilities whose method and canonical route are installed."""
    from ..command.inner.customization import SUB_OPTIONS_EXHAUSTIVE_VALUES
    from .delivery_guard import RANGES

    schemas = deepcopy(SCHEMAS if legacy else {**SCHEMAS, **EXTENDED_SCHEMAS})
    body_schemas = deepcopy(BODY_SCHEMAS)
    patch = body_schemas['PATCH', '/api/subscriptions/{id}']
    patch.update(minProperties=1, additionalProperties=False)
    patch['properties'].update({name: {'enum': list(values) + [-100]} for name, values in SUB_OPTIONS_EXHAUSTIVE_VALUES.items()})
    patch['properties'].update(length_limit={'oneOf': [{'const': -100}, {'type': 'integer', 'minimum': 0, 'maximum': 4096}]})
    patch['properties']['title']['maxLength'] = 1024
    patch['properties']['tags']['maxLength'] = 255
    patch['properties']['interval'].update(minimum=1, maximum=32767, description='null inherits defaults; non-null must meet the configured minimal_interval')
    # action=settings carries every setting PATCH accepts (same values, same meaning) plus recipient edits.
    # Keep the original schema for legacy callers, including the documented admin-only fields.
    batch = body_schemas['POST', '/api/subscriptions/batch']['properties']
    feed_fields = {
        'user_agent': {'type': ['string', 'null'], 'maxLength': 512, 'description': 'Console admin only; null restores the default User-Agent'},
        'proxy': {'type': ['string', 'null'], 'description': 'Console admin only; null follows the global proxy rules, "direct" bypasses proxies, otherwise a proxy URL'},
    }
    batch['changes'] = {
        'type': 'object', 'minProperties': 1, 'additionalProperties': False,
        'description': 'Only for action=settings. Send only the settings to change: a missing key stays as it is on every selected subscription. '
                       'Values mean the same as in PATCH /api/subscriptions/{id}. User-Agent and proxy settings require a console administrator. '
                       'Every item of the response says which groups '
                       '(subscription, fetch_options, recipients) were saved, so a failure on one subscription does not undo the others.',
        'properties': {**deepcopy(patch['properties']),
                       **(feed_fields if legacy else {}),
                       'add_recipients': {**array(CHAT_ID, maxItems=100), 'description': 'Chats that also receive the feeds behind the selection'},
                       'remove_recipients': {**array(CHAT_ID, maxItems=100), 'description': 'Chats that stop receiving the feeds behind the selection (their subscription is removed, like /unsub)'}},
    }
    if not legacy:
        extended_bodies(body_schemas, SUB_OPTIONS_EXHAUSTIVE_VALUES)
        body_schemas['POST', '/api/subscriptions/batch']['allOf'] = [
            {'if': obj({'action': {'const': action}}, ('action',)), 'then': {'required': [field]}}
            for action, field in (('settings', 'changes'), ('interval', 'interval'))
        ]
        body_schemas['PATCH', '/api/settings'].update(minProperties=1, additionalProperties=False)
        for method, path in (('POST', '/api/subscriptions/{id}/fetch-now'),
                             ('POST', '/api/subscriptions/fetch-now/batch'), ('PATCH', '/api/targets/{id}/role'),
                             ('POST', '/api/system/restart')):
            body_schemas[method, path]['additionalProperties'] = False
    installed = {(route.method, route.resource.canonical) for route in router.routes() if route.resource}
    paths = {}
    registry = LEGACY_ROUTES if legacy else AGENT_ROUTES
    conditional = {**CONDITIONAL_CAPABILITIES,
                   ('PATCH', '/api/notifications'): [
                       {'when': obj({'policy': {'type': 'object', 'anyOf': [
                           {'required': [key]} for key in ['guard_enabled', *RANGES]]}}, ('policy',)),
                        'capabilities': ['guard:write'], 'unrestricted_scope': True}
                   ]}
    for key, capability in registry.items():
        if key not in installed:
            continue
        method, path = key
        xml = method == 'GET' and path.endswith('/opml')
        success = SUCCESS_STATUS.get(key, '200')
        operation = {
            'operationId': method.lower() + '_' + path.removeprefix('/api/').replace('/', '_').replace('{', '').replace('}', '').replace('.', '_'),
            'security': [{'bearerAuth': []}],
            'x-required-capability': capability,
            'description': 'Chat and feed scopes are enforced. Telegram IDs are strings.',
            'responses': {success: {'description': 'Success', 'content': {
                'text/xml' if xml else 'application/json': {'schema': STRING if xml else response_schema(method, path)}}}},
        }
        if key in OPERATION_DESCRIPTIONS:
            operation['description'] = OPERATION_DESCRIPTIONS[key]
        if path.endswith('/recipients'):
            operation['description'] = 'Only authorized relationships are visible. append adds missing relationships; replace changes only authorized relationships and preserves all out-of-scope relationships. Empty targets may remove all authorized relationships.'
        if not legacy:
            if key in ALTERNATIVES:
                operation['x-alternative-capabilities'] = ALTERNATIVES[key]
            if key in conditional:
                operation['x-conditional-capabilities'] = conditional[key]
            if key == ('POST', '/api/backups/export'):
                operation['x-requires-unrestricted-scope'] = True
        forbidden = 'FORBIDDEN' if legacy else 'INSUFFICIENT_PERMISSION, SCOPE_DENIED or FORBIDDEN'
        for status, code in ((400, 'INVALID_REQUEST'), (401, 'UNAUTHENTICATED'), (403, forbidden),
                             (404, 'NOT_FOUND'), (409, 'CONFLICT'), (413, 'PAYLOAD_TOO_LARGE'),
                             (415, 'UNSUPPORTED_MEDIA_TYPE'), (429, 'RATE_LIMITED'), (500, 'INTERNAL_ERROR')):
            operation['responses'][str(status)] = {'description': code, 'content': {'application/json': {'schema': ref('Error')}}}
        params = query_parameters(path) if method == 'GET' else []
        if '{id}' in path:
            id_schema = (CHAT_ID if path.startswith('/api/targets/') else
                         JOB_ID if path.startswith(('/api/fetch-jobs/', '/api/fetch-batches/')) else ID)
            params.append({'name': 'id', 'in': 'path', 'required': True,
                           'schema': id_schema})
        if params:
            operation['parameters'] = params
        if key in body_schemas:
            operation['requestBody'] = {'required': True, 'content': {'application/json': {'schema': body_schemas[key]}}}
        paths.setdefault(path, {})[method.lower()] = operation
    result = {'openapi': '3.1.0', 'info': {'title': 'RSStT Agent API', 'version': WEB_VERSION}, 'paths': paths,
              'components': {'securitySchemes': {'bearerAuth': {'type': 'http', 'scheme': 'bearer'}}, 'schemas': schemas}}
    if not legacy:
        result['info']['description'] = (
            'Use GET /api/session to discover your grant. An empty x-required-capability requires only a valid token. '
            'Other operations require their indicated capability or one of x-alternative-capabilities. '
            'For each matching request-body schema in x-conditional-capabilities, all listed capabilities are also required. '
            'unrestricted_scope (including x-requires-unrestricted-scope) requires both chat and feed scopes to be null. '
            'Capabilities listed in x-global-capabilities apply to the entire instance; chat/feed scopes restrict other operations.'
        )
        result['x-capabilities'] = sorted(CAPABILITIES)
        result['x-global-capabilities'] = sorted(GLOBAL)
    return result
