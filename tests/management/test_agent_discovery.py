import asyncio
import io
import json
import os
import sys
from urllib.error import HTTPError

import pytest

from src.management import permissions
from src.management.agent_cli import http_error, main
from src.runtime_config import INTS


async def test_discovery_reports_installed_capabilities_and_payload_requirements(logged):
    _, secret = await logged.store.issue('discovery', 'token', capabilities=['delivery:test'],
                                         targets=['-1001'], feeds=[logged.feed.id])
    headers = {'Authorization': f'Bearer {secret}'}
    session = await (await logged.client.get('/api/session', headers=headers)).json()
    assert session['permission'] == 'custom'
    assert session['capabilities'] == ['delivery:test']
    assert session['targets'] == ['-1001'] and session['feeds'] == [logged.feed.id]
    spec = await (await logged.client.get('/api/openapi.json', headers=headers)).json()
    paths = spec['paths']
    installed = {(route.method, route.resource.canonical)
                 for route in logged.client.server.app.router.routes() if route.resource}
    advertised = {(method.upper(), path): op['x-required-capability']
                  for path, operations in paths.items() for method, op in operations.items()}
    assert advertised == {route: capability for route, capability in permissions.ROUTES.items() if route in installed}
    assert set(spec['x-global-capabilities']) == permissions.GLOBAL
    assert set(spec['x-capabilities']) == permissions.CAPABILITIES
    assert advertised['GET', '/api/session'] == advertised['GET', '/api/openapi.json'] == ''
    fetch = paths['/api/subscriptions/{id}/fetch-now']['post']
    assert fetch['x-alternative-capabilities'] == ['delivery:test']
    assert {tuple(c['capabilities']) for c in fetch['x-conditional-capabilities']} == {('fetch:run',), ('delivery:test',)}
    assert fetch['responses']['202']['content']['application/json']['schema']['$ref'].endswith('/FetchJob')
    assert set(paths['/api/fetch-jobs/{id}']['get']['parameters'][0]['schema']) == {'type', 'pattern'}
    runtime = paths['/api/runtime-config']['patch']['requestBody']['content']['application/json']['schema']
    assert runtime['additionalProperties'] is False
    assert set(runtime['properties']) == permissions.RUNTIME_KEYS
    for key in permissions.RUNTIME_KEYS & INTS.keys():
        field = runtime['properties'][key]
        assert (field['minimum'], field['maximum']) == INTS[key]
    assert 'required_permission' in spec['components']['schemas']['Error']['properties']

    async def cli(*args):
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'src.management.agent_cli', '--url', str(logged.client.make_url('')).rstrip('/'),
            *args, env={**os.environ, 'RSSTT_TOKEN': secret},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await process.communicate()
        assert secret.encode() not in out + err
        return process.returncode, out, err

    code, out, _ = await cli('--permissions')
    assert code == 0 and json.loads(out) == session
    code, out, _ = await cli('--openapi')
    assert code == 0 and json.loads(out) == spec
    code, _, err = await cli('/api/settings')
    assert code == 1
    error = json.loads(err)
    assert error['status'] == 403 and error['code'] == 'INSUFFICIENT_PERMISSION'
    assert error['required_permission'] == 'settings:read' and '--permissions' in error['hint']


def test_cli_dry_run_redacts_body_query_and_requires_risk_confirmation(tmp_path, monkeypatch, capsys):
    def no_network(*args, **kwargs):
        raise AssertionError('Dry run or missing confirmation must never connect')
    monkeypatch.setattr('urllib.request.build_opener', no_network)
    monkeypatch.delenv('RSSTT_TOKEN', raising=False)
    data = tmp_path / 'config.json'
    data.write_text(json.dumps({'action': 'delete', 'channel': 'bark', 'channels': {'bark': {
        'url': 'https://example.invalid/private-feed-url', 'headers': {'X-Key': 'private-header'},
        'rst_private_key': 'private-field'}}, 'changes': {'remove_recipients': ['-1001']}}))
    args = ['--url', 'http://127.0.0.1:8730', '--method', 'POST', '--data', str(data),
            '/api/notifications/test?q=private-query']
    assert main(args) == 0
    out = capsys.readouterr().out
    assert all(value not in out for value in ('private-feed-url', 'private-header', 'rst_private_key',
                                               'private-field', 'private-query'))
    plan = json.loads(out)
    assert plan['dry_run'] and plan['path'] == '/api/notifications/test'
    assert plan['requires'] == ['--apply', '--confirm-delete', '--confirm-risk']
    with pytest.raises(SystemExit):
        main([*args, '--apply', '--confirm-delete'])
    assert '--confirm-risk' in capsys.readouterr().err


def test_http_error_redacts_echoed_request_data(capsys):
    token = 'rst_test_credential'
    secret_url = 'https://example.invalid/private-url'
    secret_header = 'a-private-notification-header'
    secret_query = 'private-query'
    bot_token = '123456:A' + 'b' * 30
    payload = {'code': 'INSUFFICIENT_PERMISSION', 'required_permission': 'notifications:write',
               'error': f'Rejected {token} {secret_url} {bot_token} {secret_header} {secret_query}'}
    error = HTTPError('http://127.0.0.1/api/notifications', 403, '', {}, io.BytesIO(json.dumps(payload).encode()))
    assert http_error(error, token, {'headers': {'X-Test': secret_header}}, 'q=' + secret_query) == 1
    output = capsys.readouterr().err
    assert all(value not in output for value in (token, secret_url, bot_token, secret_header, secret_query))
    result = json.loads(output)
    assert result['code'] == payload['code'] and result['required_permission'] == payload['required_permission']
